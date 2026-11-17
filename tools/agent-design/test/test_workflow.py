"""Connected design loop: real rendered interactions; provider output is a labeled fixture."""
import base64
import html
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

TOOL=Path(__file__).resolve().parents[1];sys.path.insert(0,str(TOOL))
from design_browser import DesignError
from design_contract import digest,compile_contract
from design_continuity import freeze_context,continuation,context_for
from design_reproduce import reproduce,builder_request,audit_candidate,document_check
from design_interaction import protect
from design_ballot import prepare_ballot,public_html
from design_state import Round,write_new
from test_contract import facts
from test_reproduce import model,PAGE
import struct
import zlib

def png():
    def chunk(tag,value):return struct.pack('>I',len(value))+tag+value+struct.pack('>I',zlib.crc32(tag+value))
    return b'\x89PNG\r\n\x1a\n'+chunk(b'IHDR',struct.pack('>IIBBBBB',32,32,8,0,0,0,0))+chunk(b'IDAT',zlib.compress((b'\0'+b'\xff'*32)*32))+chunk(b'IEND',b'')
import test_ballot


def interactive_facts():
    value=facts()
    value['nodes'] += [{'id':'details','text':'Details','required':False}, {'id':'search','text':'Search','role':'label'}]
    value['design']={'brief':'Dense local test interface','interactive':True,
                     'behavior':['Open toggles details. Search accepts a query.'],
                     'must_keep':['Owner copy and score'],'may_change':['Typography and spacing'],
                     'interactions':[
                         {'action':'click','selector':'#open','expect':{'selector':'#details','text':'Details','visible':True}},
                         {'action':'fill','selector':'#search','value':'hello','expect':{'selector':'#search','value':'hello'}}]}
    return value

INTERACTIVE=PAGE.replace('<button data-node-id="open">','<button id="open" data-node-id="open">').replace('</html>', '''
<label for="search" data-node-id="search">Search</label><input id="search">
<p hidden id="details" data-node-id="details">Details</p>
<script>document.querySelector('#open').addEventListener('click',()=>{document.querySelector('#details').hidden=false;});</script></html>''')

class FixtureBuilder:
    def __init__(self,page=INTERACTIVE):self.requests=[];self.page=page
    def post(self,endpoint,payload,folder):
        self.requests.append(payload)
        if len(self.requests)>3:raise DesignError('fixture refuses unexpected repeated repairs')
        receipt={'response':{'status':'completed','output':[{'content':[{'type':'output_text','text':json.dumps({'html':self.page,'implementation_decisions':['Synthetic provider fixture, not owner feedback.']})}]}]}}
        write_new(folder/'request.json',{'payload':payload});write_new(folder/'response.json',receipt);return receipt


class WorkflowTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory(dir=TOOL.parents[1]/'.dev');self.root=Path(self.tmp.name)
    def tearDown(self):self.tmp.cleanup()
    def test_html_first_interactions_and_public_ballot(self):
        with Round(self.root/'one',create=True) as r:
            r.initialize('Owner copy.',interactive_facts(),start='html',design_context={'history':[],'assets':[]})
            provider=FixtureBuilder()
            result=reproduce(r,candidates=1,provider=provider,lookup=model)
            self.assertEqual(result['stage'],'pages_ready');self.assertEqual(len(provider.requests),1)
            page=result['pages'][0];audit=json.loads(r.resolve(page['audit']).read_text())
            self.assertTrue(audit['clean']);self.assertEqual(len(audit['viewports']),3)
            self.assertTrue(audit['viewports'][1]['interaction']['passed'])
            prepared=prepare_ballot(r,'pages',prepare_only=True)
            self.assertEqual(prepared['stage'],'page_ballot_pending')
            source=Path(prepared['ballot']).read_text()
            self.assertIn('sandbox="allow-scripts"',source);self.assertIn('Content-Security-Policy',source)
            self.assertNotIn('allow-same-origin',source)
    def test_broken_interaction_and_post_click_clipping_do_not_pass(self):
        contract=compile_contract('Owner copy.',interactive_facts())
        for name,source in [('dead',INTERACTIVE.replace("document.querySelector('#details').hidden=false;",'')),
                            ('clip',INTERACTIVE.replace("document.querySelector('#details').hidden=false;","document.querySelector('#details').hidden=false;document.body.style.width='3000px';"))]:
            path=self.root/(name+'.html');path.write_text(protect(source))
            audit=audit_candidate(path,contract,self.root/(name+'-checks'))
            self.assertFalse(audit['clean'])
            if name=='dead':self.assertTrue(audit['interaction_failures'])
            else:self.assertFalse(audit['viewports'][1]['clean'])
    def test_direct_plan_freeze_and_no_image_approval_invention(self):
        with Round(self.root/'direct',create=True) as r:
            r.initialize('Owner copy.',facts(),start='html')
            provider=FixtureBuilder(PAGE)
            result=reproduce(r,dry_run=True,provider=provider,lookup=model)
            self.assertEqual(result['builders'],3);self.assertEqual(provider.requests,[])
            self.assertNotIn('selected_images',r.state)
        with Round(self.root/'explore',create=True) as r:
            r.initialize('Owner copy.',facts(),start='images')
            with self.assertRaises(DesignError):reproduce(r,provider=FixtureBuilder(),lookup=model)
    def test_external_direction_and_baseline_are_frozen_and_in_actual_payload(self):
        ref=self.root/'reference.png';ref.write_bytes(png())
        f=facts();f['design']={'baseline_image':str(ref),'direction_images':[{'path':str(ref),'note':'Keep this toolbar, not the colors.'}]}
        packet=freeze_context(f)
        with Round(self.root/'r',create=True) as r:
            r.initialize('Owner copy.',f,start='html',design_context=packet)
            ref.write_bytes(b'changed')
            request=builder_request(model('text'),r.contract(),None,None,context=context_for(r))
            content=request['input'][0]['content']
            visuals=[v for v in content if v['type']=='input_image'];self.assertEqual(len(visuals),2)
            self.assertEqual(base64.b64decode(visuals[0]['image_url'].split(',')[1]),png())
            self.assertIn('Keep this toolbar',json.dumps(content))
            self.assertIn('Current design (baseline',__import__('design_ballot').make_ballot('x',[],packet['assets'][0]))
    def test_feedback_rounds_preserve_verbatim_notes_and_rejected_sources(self):
        # Reuse real local receipt importer; synthetic fixture votes are not human approval.
        fixture=test_ballot.BallotTests();fixture.setUp()
        try:
            submitted,receipt,note,key=fixture.submission(selected=[],note='Keep spacing.\nReject colors. Combine the toolbar later.')
            from design_ballot import import_ruling
            import_ruling(fixture.r,'images',submitted,receipt)
            packet=continuation(fixture.r)
            self.assertEqual(packet['history'][-1]['rulings'][0]['feedback'][key],note)
            self.assertEqual(packet['history'][-1]['selected_images'],[])
            self.assertEqual(packet['assets'][0]['role'],'reviewed image, not selected')
            with Round(self.root/'next',create=True) as r:
                r.initialize('Owner copy.',facts(),start='html',design_context=packet)
                payload=builder_request(model('text'),r.contract(),None,None,context=context_for(r))
                self.assertIn(note,json.loads(payload['input'][0]['content'][0]['text'].split('FROZEN WORK PACKET\n')[1])['design_context']['history'][-1]['rulings'][0]['feedback'][key])
                self.assertTrue(any(c['type']=='input_image' for c in payload['input'][0]['content']))
                packet2=continuation(r,'Keep the accepted spacing in the next round too.')
                self.assertEqual(packet2['history'][0],packet['history'][0])
                self.assertNotIn('selected_pages',r.state)
            frozen=self.root/'next/inputs/design-context.json';frozen.write_text('{}')
            with self.assertRaises(DesignError):
                with Round(self.root/'next'):pass
        finally:fixture.tearDown()
    def test_cli_html_first_and_linked_round_without_provider(self):
        f=self.root/'facts.json';f.write_text(json.dumps(facts()));c=self.root/'copy.md';c.write_text('Owner copy.')
        run=lambda args:subprocess.run([str(TOOL/'agent-design'),*args],capture_output=True,text=True)
        out=run(['brief','--copy',str(c),'--facts',str(f),'--round',str(self.root/'cli')])
        self.assertEqual(out.returncode,0,out.stderr);self.assertEqual(json.loads(out.stdout)['start'],'html')
        notes=self.root/'notes.md';notes.write_text('Keep the controls. Refine the spacing.')
        out=run(['brief','--from-round',str(self.root/'cli'),'--feedback',str(notes),'--round',str(self.root/'cli-next')])
        self.assertEqual(out.returncode,0,out.stderr)
        with Round(self.root/'cli-next') as r:self.assertIn('Keep the controls',json.dumps(context_for(r)))
    def test_live_prototype_blocks_network_and_checks_typed_values(self):
        from design_browser import Browser
        from design_interaction import candidate_url
        page=self.root/'network.html'
        page.write_text(protect(INTERACTIVE))
        from http.server import BaseHTTPRequestHandler,ThreadingHTTPServer
        import threading
        import urllib.request
        hits=[]
        class Probe(BaseHTTPRequestHandler):
            def log_message(self,*args):pass
            def do_GET(self):
                hits.append(self.path);self.send_response(200);self.send_header('Access-Control-Allow-Origin','*');self.end_headers();self.wfile.write(b'ok')
        probe=ThreadingHTTPServer(('127.0.0.1',0),Probe)
        thread=threading.Thread(target=probe.serve_forever,daemon=True);thread.start()
        target='http://127.0.0.1:'+str(probe.server_port)+'/probe'
        with urllib.request.urlopen(target) as response:self.assertEqual(response.read(),b'ok')
        hits.clear()
        browser=Browser()
        try:
            with candidate_url(page,True) as url:
                browser.open(url,(800,600))
                result=browser.evaluate("fetch("+json.dumps(target)+").then(()=>false,()=>true)")
                self.assertIs(result,True);self.assertEqual(hits,[])
                browser.call('fill','#search','unexpected')
                from design_browser import TOOL as source
                config={'control_values':[{'selector':'#search','value':'hello','source':'fixture expectation'}]}
                audit=browser.evaluate('('+(source/'polish.js').read_text()+')('+json.dumps(config)+')')
                self.assertFalse(audit['complete']);self.assertTrue(audit['coverage']['uninspected_control_values'])
        finally:
            browser.close();probe.shutdown();probe.server_close();thread.join()
    def test_image_ruling_without_measurements_carries_notes_and_actual_image(self):
        from test_reproduce import prepared_round
        r=prepared_round(self.root/'image-first')
        try:
            r.state['stage']='images_ruled';r.state['measurements']={}
            r.state['rulings']=[{'stage':'images','feedback':{'candidate-1':'Keep the structure, change the controls.'},'blind_key':{'1':{'id':'image-fixture'}},'selected_labels':['1'],'submitted_sha256':'fixture'}]
            builder=FixtureBuilder(PAGE)
            result=reproduce(r,provider=builder,lookup=model)
            self.assertEqual(result['stage'],'pages_ready')
            payload=builder.requests[0]['input'][0]['content']
            self.assertIn('Keep the structure',payload[0]['text'])
            self.assertTrue(any(c['type']=='input_image' for c in payload))
            reproduce(r,provider=builder,lookup=model)
            self.assertEqual(len(builder.requests),1)
        finally:r.__exit__(None,None,None)
    def test_interactions_require_expectations_and_network_is_blocked(self):
        f=interactive_facts();f['design']['interactions'][0].pop('expect')
        with self.assertRaises(DesignError):compile_contract('Owner copy.',f)
        self.assertTrue(document_check('<!doctype html><script src="https://example.com/a.js"></script>',True))
        self.assertIn("connect-src 'none'",html.unescape(protect(INTERACTIVE)))
        self.assertIn('Content-Security-Policy',public_html(protect(INTERACTIVE)))

if __name__=='__main__':unittest.main()
