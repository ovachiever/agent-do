"""Explicit protected image regions, with original model output kept as evidence."""
import hashlib
import json
from pathlib import Path
import shutil
import subprocess
from design_browser import DesignError
from design_state import write_new


def run(args):
    result=subprocess.run(args,capture_output=True)
    if result.returncode:raise DesignError('reference composition failed: '+result.stderr.decode(errors='replace'))
    return result.stdout


def check_regions(record,size):
    regions=record.contract().get('preserve_regions',[])
    if not regions:return None
    ref=record.state['inputs'].get('reference-image')
    if not ref:raise DesignError('preserve_regions requires a frozen reference image')
    codec=shutil.which('magick')
    if not codec:raise DesignError('protected-region composition requires an existing ImageMagick installation')
    path=record.resolve(ref['path'])
    rw,rh=map(int,run([codec,'identify','-format','%w %h',str(path)]).split())
    width,height=map(int,size.split('x'))
    if not isinstance(regions,list):raise DesignError('preserve_regions must be a list of x,y,width,height rectangles')
    for box in regions:
        if (not isinstance(box,list) or len(box)!=4 or any(type(v)!=int for v in box)
                or min(box[:2])<0 or min(box[2:])<=0 or box[0]+box[2]>min(rw,width)
                or box[1]+box[3]>min(rh,height)):
            raise DesignError('protected rectangle lies outside the reference or output canvas')
    return codec,path,regions


def compose(record,data,attempt,size):
    checked=check_regions(record,size)
    if not checked:return data
    codec,reference,regions=checked
    raw=attempt/'model-image.png'
    if raw.exists():
        if raw.read_bytes()!=data:raise DesignError('preserved model image changed')
    else:write_new(raw,data)
    args=[codec,str(raw)]
    for x,y,w,h in regions:
        args+=['(',str(reference),'-crop',f'{w}x{h}+{x}+{y}','+repage',')','-geometry',f'+{x}+{y}','-compose','Copy','-composite']
    rendered=run(args+['png:-'])
    # Verify actual decoded pixels in each protected region, not just commands.
    checked_path=attempt/'protected-preview.png'
    if checked_path.exists():
        if checked_path.read_bytes()!=rendered:raise DesignError('protected composition differs from the saved attempt')
    else:write_new(checked_path,rendered)
    proofs=[]
    for x,y,w,h in regions:
        crop=['-crop',f'{w}x{h}+{x}+{y}','+repage','-alpha','on','-depth','8','rgba:-']
        expected=run([codec,str(reference),*crop]);actual=run([codec,str(checked_path),*crop])
        if expected!=actual:raise DesignError('protected reference pixels changed during composition')
        proofs.append({'rectangle':[x,y,w,h],'rgba_sha256':hashlib.sha256(actual).hexdigest()})
    proof={'reference_sha256':record.state['inputs']['reference-image']['sha256'],'regions':proofs,
           'model_image':'model-image.png','composition':'original reference pixels over generated surroundings'}
    receipt=attempt/'preservation.json'
    if not receipt.exists():write_new(receipt,proof)
    return rendered
