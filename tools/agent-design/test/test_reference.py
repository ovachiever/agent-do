import json
from pathlib import Path
import sys,tempfile,unittest
TOOL=Path(__file__).resolve().parents[1];sys.path.insert(0,str(TOOL))
from design_reference import check_regions,compose,run
from design_state import Round
from design_browser import DesignError
from test_contract import facts

class ReferenceTests(unittest.TestCase):
    def test_actual_composition_keeps_protected_pixels_and_raw_generation(self):
        with tempfile.TemporaryDirectory(dir=TOOL.parents[1]/'.dev') as tmp:
            p=Path(tmp);ref=p/'ref.png';ref.write_bytes(run(['magick','-size','32x32','xc:red','png:-']))
            with Round(p/'round',create=True) as r:
                r.initialize('',{**facts(),'reference_image':str(ref),'preserve_regions':[[8,8,16,16]]})
                attempt=r.attempt('fixture');blue=run(['magick','-size','32x32','xc:blue','png:-'])
                result=compose(r,blue,attempt,'32x32');self.assertNotEqual(result,blue)
                self.assertEqual((attempt/'model-image.png').read_bytes(),blue)
                self.assertEqual(len(json.loads((attempt/'preservation.json').read_text())['regions']),1)
                self.assertEqual(compose(r,blue,attempt,'32x32'),result)
                with self.assertRaises(DesignError):check_regions(r,'10x10')
