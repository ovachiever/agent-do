"""Local prototype execution and declared, observable browser interactions."""
import html
import json
import re
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import threading
from design_browser import DesignError

CSP="default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; img-src data:; font-src data:; connect-src 'none'; form-action 'none'; base-uri 'none'; frame-src 'none'; object-src 'none'"


def protect(source):
    # A stored policy survives public metadata stripping and srcdoc embedding.
    policy='<meta http-equiv="Content-Security-Policy" content="'+html.escape(CSP,quote=True)+'">'
    return re.sub(r'<!doctype html>',lambda m:m[0]+policy,source,count=1,flags=re.I)


@contextmanager
def candidate_url(path, interactive):
    if not interactive:
        yield path.resolve().as_uri();return
    raw=path.read_bytes()
    class Handler(BaseHTTPRequestHandler):
        def log_message(self,*args):pass
        def do_GET(self):
            if self.path!='/':self.send_error(404);return
            self.send_response(200)
            self.send_header('Content-Type','text/html; charset=utf-8')
            self.send_header('Content-Security-Policy',CSP+"; sandbox allow-scripts")
            self.send_header('Cache-Control','no-store')
            self.end_headers();self.wfile.write(raw)
    server=ThreadingHTTPServer(('127.0.0.1',0),Handler)
    thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start()
    try:yield 'http://127.0.0.1:'+str(server.server_port)+'/'
    finally:server.shutdown();server.server_close();thread.join()


def exercise(browser,step):
    selector=step['selector']
    # Use browse's actual click/fill actions, not an injected synthetic event.
    if step['action']=='click':browser.call('click',selector)
    else:browser.call('fill',selector,step['value'])
    expectation=step['expect']
    expression='''(()=>{const e=document.querySelector(%s);if(!e)return %s;
const visible=!!(e.getClientRects().length && getComputedStyle(e).visibility!=='hidden');
return %s})()''' % (json.dumps(expectation['selector']),
                    'true' if expectation.get('visible') is False and len(expectation)==2 else 'false',
                    ' && '.join([
                        'visible === '+json.dumps(expectation['visible']) if 'visible' in expectation else 'true',
                        'e.textContent.trim() === '+json.dumps(expectation['text']) if 'text' in expectation else 'true',
                        'e.value === '+json.dumps(expectation['value']) if 'value' in expectation else 'true']))
    browser.call('wait','--fn',expression,'--timeout-ms','5000',timeout=6)
    if browser.evaluate(expression) is not True:raise DesignError('interaction expectation failed')
    return {'step':step,'passed':True}
