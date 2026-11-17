"""Normal vision-capable frontend builders, followed by independent live checks."""
import base64
from html.parser import HTMLParser
import json
from pathlib import Path

from design_browser import Browser,DesignError
from design_contract import check_copy,digest
from design_provider import authority,Provider
from design_state import write_new
from design_continuity import context_for,review_packet
from design_interaction import protect,candidate_url,exercise

OUTPUT_SCHEMA={'type':'object','properties':{'html':{'type':'string'},'implementation_decisions':{'type':'array','items':{'type':'string'}}},
               'required':['html','implementation_decisions'],'additionalProperties':False}

BUILDER_RULES='''You are a frontend designer building a complete, precise, working browser mockup from an owner brief.
Use your normal HTML, CSS, typography and inline SVG design abilities. Images are optional direction: composition, character, typography and materials, not pixel-perfect specifications.
Use the actual images and the owner's notes about them. A baseline is existing behavior/design, not a mandatory style.
When no chosen image exists, build directly from the brief. First establish coherent type, spacing, color and control
rules specific to this product. Keep those rules consistent. The measurement packet supplies observations, not a template.
Read the complete feedback history. Carry forward what the owner liked, correct what they rejected, and combine selected
parts when requested. Latest explicit feedback wins where it conflicts with older notes. Do not randomly restyle accepted
parts. Record the reasoning and response to feedback in implementation_decisions, never in product UI.
Honor design.behavior, design.must_keep and design.may_change. Do not invent workflows to justify a visual change.
The image is never an authority for words or figures. Re-impose the frozen owner copy and facts after interpreting its look.

CONTENT CONTRACT:
Every approved paragraph appears verbatim, exactly once, in order. Preserve punctuation and wording, including the opening
and closing. Text may cross inline elements or a heading/body boundary, but cannot be rewritten, abbreviated or repeated.
Tag each approved paragraph's element(s) with its data-copy-id. Every other visible text element must have data-node-id for
its exact allowed label or data-fact-id for its exact fact value. A label may appear only its owner-declared occurrences.
Every visible number (including dates, IDs, axes and SVG captions) must carry its own appropriate data-fact-id, binding the
specific claim, not merely an equal number elsewhere. Keep labels and their figures in their declared content group.
No invented sentences or figures. Icons, materials and typography are design choices governed by this brief, not universal bans.
Do not display contract IDs, sources or design commentary as page copy.

DIAGRAMS:
Draw diagrams with inline SVG, tagged data-diagram-kind="quantitative" or "nonquantitative". Every quantitative mark must
carry data-fact-id and data-value containing its literal source value. SVG text follows the same copy and fact contract.
Do not fabricate a plotted series to match a picture. If the source lacks quantitative data, preserve the visual role using
a nonquantitative diagram of the supplied mechanism, and record that implementation choice outside the page.

IMPLEMENTATION AND POLISH:
Return a full self-contained HTML document with inline CSS and SVG, semantic reading order, responsive behavior for all
declared viewports, accessible text and actual navigation hrefs when supplied. No iframes, canvas, rasterized text or generated CSS text.
When design.interactive is true, use inline JavaScript and native form controls for local mock interactions. No network,
external scripts, navigation outside the mockup, storage, live backend mutations or real authentication. All content and
assets must be self-contained. Implement every declared interaction and expectation. Otherwise do not use scripts or forms.
Use ordinary HTML text so every word can be checked. Interactive fonts must be embedded or use system families;
static pages may load fonts from approved sources. No screenshot-as-page. Never hide, clip, delete, shrink text to illegibility, or weaken an audit to
pass. Fix relationships and proportions while honoring the selected direction and owner's feedback. Keep short phrases together, avoid
single-word orphan tails, duplicate sentences, clipped captions, floating paired controls and horizontal overflow.
The external checker is independent of you. Its full measurements and renders are supplied on repair. Continue until all
declared viewport checks pass. Return JSON with html and implementation_decisions; commentary never enters visible copy.
'''


class DocumentCheck(HTMLParser):
    def __init__(self,interactive=False):super().__init__(convert_charrefs=True);self.findings=[];self.interactive=interactive
    def handle_starttag(self,tag,attributes):
        attrs=dict(attributes)
        forbidden=('iframe','canvas','video','object','embed') if self.interactive else ('script','iframe','canvas','img','video','object','embed','input','textarea')
        if tag in forbidden:
            self.findings.append({'code':'uninspectable_or_executable_content','tag':tag})
        if self.interactive and ((tag=='script' and attrs.get('src')) or (tag=='img' and not attrs.get('src','').startswith('data:image/')) or (tag=='a' and not attrs.get('href','#').startswith('#')) or tag=='base' or (tag=='meta' and attrs.get('http-equiv','').lower()=='refresh')):
            self.findings.append({'code':'external_prototype_resource','tag':tag})
        if not self.interactive and any(k.lower().startswith('on') for k in attrs):self.findings.append({'code':'event_handler','tag':tag})
        if tag=='svg' and attrs.get('data-diagram-kind') not in ('quantitative','nonquantitative'):
            self.findings.append({'code':'diagram_kind_missing'})


def document_check(html,interactive=False):
    parser=DocumentCheck(interactive);parser.feed(html)
    if '<!doctype html>' not in html.lower():parser.findings.append({'code':'doctype_missing'})
    return parser.findings


def audit_candidate(path,contract,folder,browser=None):
    path=Path(path);folder=Path(folder);raw=path.read_bytes();interactive=bool(contract.get('design',{}).get('interactive'))
    document_findings=document_check(raw.decode(),interactive)
    result={'schema':1,'html_sha256':digest(raw),'document_findings':document_findings,'viewports':[],'clean':False}
    if document_findings:
        write_new(folder/'audit.json',result);return result
    own=browser is None;browser=browser or Browser()
    try:
        with candidate_url(path,interactive) as url:
            for ordinal,view in enumerate(contract['viewports']):
                config=dict(contract['polish'])
                config['phrases']=[*config.get('phrases',[]),*[{'text':n['text'],'source':n['source']} for n in contract['nodes'] if n.get('text') and n.get('role') in ('label','action','figure')]]
                steps=[None,*contract.get('design',{}).get('interactions',[])]
                for index,step in enumerate(steps):
                    interaction=None
                    if step is None:polish=browser.polish(url,(view['width'],view['height']),config)
                    else:
                        try:interaction=exercise(browser,step)
                        except DesignError as error:
                            result.setdefault('interaction_failures',[]).append({'step':step,'error':str(error)});break
                        if 'value' in step['expect']:
                            config['control_values']=[p for p in config.get('control_values',[]) if p['selector']!=step['expect']['selector']]
                            config['control_values'].append({'selector':step['expect']['selector'],'value':step['expect']['value'],'source':'frozen design interaction '+str(index)})
                        # Measure the state produced by the action without reloading it.
                        browser.settle({'timeout_ms':60000})
                        from design_browser import TOOL
                        polish=browser.evaluate('('+(TOOL/'polish.js').read_text()+')('+json.dumps(config)+')')
                    copy=check_copy(polish,contract)
                    diagram_findings=browser.evaluate('''(()=>{const issues=[];for(const svg of document.querySelectorAll('svg[data-diagram-kind="quantitative"]')) {
                      for(const mark of svg.querySelectorAll('[data-value]')) if(!mark.dataset.factId) issues.push({code:'unbound_quantitative_mark',value:mark.dataset.value});
                      if(!svg.querySelector('[data-fact-id][data-value]')) issues.push({code:'quantitative_diagram_without_source_values'});
                    }return issues})()''')
                    name=str(ordinal) if index==0 else str(ordinal)+'-interaction-'+str(index)
                    render=folder/(name+'.png');browser.screenshot(render)
                    row={'viewport':view,'polish':polish,'copy':copy,'diagram_findings':diagram_findings,'interaction':interaction,
                         'render':render.name,'render_sha256':digest(render.read_bytes()),
                         'clean':polish['clean'] and polish.get('complete',False) and copy['clean'] and not diagram_findings}
                    write_new(folder/(name+'.json'),row);result['viewports'].append(row)
    finally:
        if own:browser.close()
    if path.read_bytes()!=raw:raise DesignError('candidate HTML changed while it was being audited')
    result['clean']=not result.get('interaction_failures') and bool(result['viewports']) and all(v['clean'] for v in result['viewports'])
    write_new(folder/'audit.json',result);return result


def response_output(receipt):
    response=receipt['response']
    if response.get('status')!='completed':raise DesignError('builder response was incomplete: '+str(response.get('incomplete_details') or response.get('status')))
    text=''.join(c.get('text','') for item in response.get('output',[]) for c in item.get('content',[]) if c.get('type')=='output_text')
    try:value=json.loads(text)
    except ValueError:raise DesignError('builder did not return the required structured HTML document') from None
    if not isinstance(value.get('html'),str) or not value['html'].strip():raise DesignError('builder returned no HTML')
    return value


def builder_request(model,contract,image,measurement,previous=None,context=None,variant=None):
    context=context or {}
    packet={'contract':contract,'measurement':measurement,'previous_attempt':previous,'variant':variant,
            'design_context':{k:v for k,v in context.items() if k!='assets'},
            'visual_sources':[{k:v for k,v in a.items() if k!='data'} for a in context.get('assets',[])]}
    content=[{'type':'input_text','text':BUILDER_RULES+'\nFROZEN WORK PACKET\n'+json.dumps(packet,ensure_ascii=False)}]
    if image:content.append({'type':'input_image','image_url':'data:image/png;base64,'+base64.b64encode(image).decode(),'detail':'original'})
    for visual in context.get('assets',[]):
        content.append({'type':'input_text','text':json.dumps({k:v for k,v in visual.items() if k!='data'},ensure_ascii=False)})
        content.append({'type':'input_image','image_url':'data:'+visual['mime']+';base64,'+visual['data'],'detail':'original'})
    if previous:
        for render in previous.get('render_paths',[]):
            content.append({'type':'input_image','image_url':'data:image/png;base64,'+base64.b64encode(Path(render).read_bytes()).decode(),'detail':'original'})
    return {'model':model['model'],'reasoning':{'effort':model['limits']['reasoning']},
            'max_output_tokens':model['limits']['max_output_tokens'],'store':False,
            'text':{'format':{'type':'json_schema','name':'design_reproduction','strict':True,'schema':OUTPUT_SCHEMA}},
            'input':[{'role':'user','content':content}]}


def reproduce(record,dry_run=False,retry_uncertain=False,provider=None,lookup=authority,auditor=audit_candidate,candidates=None):
    record.require('briefed','images_ruled','measured','pages_ready')
    if record.state['stage']=='briefed' and record.state.get('start')!='html':
        raise DesignError('image exploration needs an owner ruling first; use brief --start html for direct HTML')
    selected=record.state.get('selected_images',[])
    if not selected and record.state.get('start')!='html':raise DesignError('no image direction selected; start a linked HTML round to revise')
    count=candidates if candidates is not None else (len(record.state.get('build_plan',{}).get('jobs',[])) or len(selected) or 3)
    if type(count)!=int or count<1:raise DesignError('candidates must be a positive integer')
    contract=record.contract();images={i['id']:i for i in record.state['images']}
    for key in selected:
        image=images[key];measurement=record.state['measurements'].get(key)
        if digest(record.resolve(image['path']).read_bytes())!=image['sha256']:raise DesignError('chosen image changed')
        if measurement and digest(record.resolve(measurement['path']).read_bytes())!=measurement['sha256']:raise DesignError('measurement changed')
    jobs=[{'key':selected[i] if count==len(selected) else 'variant-'+str(i+1),
           'image_id':selected[i%len(selected)] if selected else None} for i in range(count)]
    plan={'jobs':jobs}
    if record.state.get('build_plan') and record.state['build_plan']!=plan:raise DesignError('candidate plan is frozen; resume with its original count')
    context=context_for(record)
    context['current_review']=review_packet(record)
    from design_continuity import asset
    for key in selected:
        context['assets'].append(asset(record.resolve(images[key]['path']).read_bytes(),'selected direction',candidate_id=key,round=record.state['id']))
    reference=record.state['inputs'].get('reference-image')
    if reference:
        context['assets'].append({'role':'existing reference','mime':reference['mime'],
                                 'data':base64.b64encode(record.resolve(reference['path']).read_bytes()).decode()})
    current=lookup('text')
    if dry_run:return {'dry_run':True,'builders':count,'model':current['model'],'reasoning':current['limits']['reasoning'],
                      'viewports':contract['viewports'],'paid_requests':0,'authority':current,'feedback_records':len(context.get('history',[])),
                      'visual_sources':len(context.get('assets',[]))+len(selected)}
    if record.state['stage']=='pages_ready':return {'stage':'pages_ready','pages':record.state['pages']}
    record.state['build_plan']=plan;record.save('candidate count and sources frozen')
    documents=record.attempt('provider-authority');write_new(documents/'text.json',current)
    provider=provider or Provider();completed={p.get('builder_id',p.get('image_id')) for p in record.state['pages']}
    for job in jobs:
        key=job['key'];image_id=job['image_id']
        if key in completed:continue
        builder=record.state.setdefault('builders',{}).setdefault(key,{'attempts':[]})
        measured=record.state['measurements'].get(image_id)
        measurement=json.loads(record.resolve(measured['path']).read_text()) if measured else None
        image=record.resolve(images[image_id]['path']).read_bytes() if image_id else None;previous=None
        # One isolated builder per chosen image. Repairs have no iteration or token budget.
        while True:
            pending=next((a for a in builder['attempts'] if not a.get('finished')),None)
            if pending:
                folder=record.resolve(pending['path'])
                if (folder/'response.json').exists():receipt=json.loads((folder/'response.json').read_text())
                elif (folder/'request.json').exists() and not (folder/'error.json').exists():
                    if not retry_uncertain:raise DesignError('builder request outcome unknown at '+str(folder)+'; use --retry-uncertain only after inspecting the receipt')
                    pending['finished']=True;pending['status']='uncertain_replacement_authorized';record.save('uncertain builder request retained');continue
                else:
                    pending['finished']=True;pending['status']='request_failed';record.save('failed builder request retained');continue
            else:
                finished=[a for a in builder['attempts'] if a.get('audit')]
                if finished:
                    last=finished[-1];last_folder=record.resolve(last['path'])
                    previous={'html':(last_folder/'page.html').read_text(),'audit':json.loads(record.resolve(last['audit']).read_text()),
                              'render_paths':[str(p) for p in record.resolve(last['audit']).parent.glob('*.png')]}
                invalid=[a for a in builder['attempts'] if a.get('status')=='invalid_output']
                if invalid:
                    previous=previous or {}
                    previous['output_contract_failure']=invalid[-1]['error']
                folder=record.attempt('builders/'+key)
                pending={'path':str(folder.relative_to(record.path)),'finished':False};builder['attempts'].append(pending)
                record.save('builder '+key+' request prepared')
                payload=builder_request(current,contract,image,measurement,previous,context,{"index":jobs.index(job)+1,"count":count,"instruction":"Explore a coherent alternative within the same brief; retain feedback decisions."})
                try:receipt=provider.post('responses',payload,folder)
                except DesignError:
                    for name in ('error.json','uncertain.json'):
                        if (folder/name).exists():record.record_usage(folder/name,json.loads((folder/name).read_text()),'reproduce')
                    raise
            record.record_usage(folder/'response.json',receipt,'reproduce')
            try:output=response_output(receipt)
            except DesignError as error:
                pending['finished']=True;pending['status']='invalid_output';pending['error']=str(error)
                pending['usage']=receipt.get('usage','usage not returned');record.save('incomplete builder output retained')
                continue
            if contract.get('design',{}).get('interactive'):output['html']=protect(output['html'])
            page=folder/'page.html'
            if page.exists():
                if page.read_text()!=output['html']:raise DesignError('builder HTML differs from original response')
            else:write_new(page,output['html'])
            if not (folder/'decisions.json').exists():write_new(folder/'decisions.json',output['implementation_decisions'])
            # Reuse a completed check after interruption; never overwrite partial audit files.
            check_path=folder/'checks'
            if (check_path/'audit.json').exists():audit=json.loads((check_path/'audit.json').read_text())
            else:
                if check_path.exists():check_path=record.attempt(str((folder/'checks-retry').relative_to(record.path)))
                audit=auditor(page,contract,check_path)
            pending.update({'finished':True,'status':'passed' if audit['clean'] else 'repair_needed',
                            'audit':str((check_path/'audit.json').relative_to(record.path)),'usage':receipt.get('usage','usage not returned')})
            if audit['clean']:
                record.state['pages'].append({'id':'page-'+key,'image_id':image_id,'builder_id':key,'path':str(page.relative_to(record.path)),
                    'sha256':digest(page.read_bytes()),'audit':pending['audit'],'audit_sha256':digest((check_path/'audit.json').read_bytes()),
                    'renders':[{'path':str((check_path/v['render']).relative_to(record.path)),'sha256':v['render_sha256'],'viewport':v['viewport']} for v in audit['viewports']]})
                record.save('passing page '+key+' ready for the owner ballot');break
            record.save('builder '+key+' measured: '+pending['status'])
    record.transition('pages_ready')
    return {'stage':record.state['stage'],'pages':record.state['pages'],'usage':record.state['usage']}
