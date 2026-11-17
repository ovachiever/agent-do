"""Freeze prior human reviews and their actual visual/page sources into a new round."""
import base64
import json
from pathlib import Path
from design_browser import DesignError
from design_contract import digest


def asset(data, role, **metadata):
    mime=('image/png' if data.startswith(b'\x89PNG\r\n\x1a\n') else
          'image/jpeg' if data.startswith(b'\xff\xd8\xff') else None)
    if not mime:raise DesignError('design reference must be PNG or JPEG')
    return {'role':role,'mime':mime,'sha256':digest(data),'data':base64.b64encode(data).decode(),**metadata}


def context_for(record):
    entry=record.state['inputs'].get('design-context')
    return json.loads(record.resolve(entry['path']).read_text()) if entry else {'history':[],'assets':[]}


def review_packet(record):
    """Use recorded words, not a model summary or an inferred approval."""
    return {'round':record.state['id'],'stage':record.state['stage'],
            'selected_images':record.state.get('selected_images',[]),
            'selected_pages':record.state.get('selected_pages',[]),
            'rulings':[{'stage':r['stage'],'feedback':r['feedback'],'blind_key':r['blind_key'],
                        'selected_labels':r['selected_labels'],'submitted_sha256':r['submitted_sha256']}
                       for r in record.state.get('rulings',[])]}


def continuation(record, feedback=None):
    if not record.state.get('rulings') and not feedback:
        raise DesignError('a continuation needs saved review notes or an explicit --feedback file')
    packet=context_for(record)
    packet['history'].append(review_packet(record))
    packet['parent']={'round':str(record.path),'manifest_sha256':digest((record.path/'manifest.json').read_bytes())}
    packet['prior_pages']=[]
    # Keep earlier chosen direction and baseline, but never silently choose a rejected candidate.
    for kind in ('images','pages'):
        selected=set(record.state.get('selected_'+kind,[]))
        for candidate in record.state[kind]:
            data=record.resolve(candidate['path']).read_bytes()
            if digest(data)!=candidate['sha256']:raise DesignError('selected source changed: '+candidate['id'])
            if kind=='images':packet['assets'].append(asset(data,'selected direction' if candidate['id'] in selected else 'reviewed image, not selected',candidate_id=candidate['id'],round=record.state['id']))
            else:
                packet['prior_pages'].append({'id':candidate['id'],'round':record.state['id'],'html':data.decode(),'sha256':candidate['sha256'],'selected':candidate['id'] in selected})
                for render in candidate['renders']:
                    raw=record.resolve(render['path']).read_bytes()
                    if digest(raw)!=render['sha256']:raise DesignError('selected page render changed')
                    packet['assets'].append(asset(raw,'selected prior page render' if candidate['id'] in selected else 'reviewed page, not selected',candidate_id=candidate['id'],round=record.state['id']))
    if feedback is not None:packet['history'].append({'source':'explicit feedback file','feedback':feedback})
    return packet


def freeze_context(facts, packet=None):
    packet=json.loads(json.dumps(packet or {'history':[],'assets':[]}))
    design=facts.get('design',{})
    if design.get('baseline_image'):
        for previous in packet['assets']:
            if previous['role']=='baseline':previous['role']='previous baseline'
    for role,entries in [('baseline', [design['baseline_image']] if design.get('baseline_image') else []),
                         ('chosen direction',design.get('direction_images',[]))]:
        for entry in entries:
            if isinstance(entry,str):entry={'path':entry,'note':''}
            if not isinstance(entry,dict) or not isinstance(entry.get('path'),str) or not isinstance(entry.get('note',''),str):
                raise DesignError('design images need a path and optional note')
            packet['assets'].append(asset(Path(entry['path']).expanduser().read_bytes(),role,note=entry.get('note','')))
    return packet
