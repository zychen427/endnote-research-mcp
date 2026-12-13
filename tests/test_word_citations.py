import sys
import tempfile
import unittest
import zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'server'))
import word_citations as wc

W = 'http://schemas.openxmlformats.org/wordprocessingml/2006/main'
def field(name):
    return (f'<w:r><w:fldChar w:fldCharType="begin"/></w:r>'
            f'<w:r><w:instrText> REF {name} \\h </w:instrText></w:r>'
            '<w:r><w:fldChar w:fldCharType="separate"/></w:r>'
            '<w:r><w:t>1</w:t></w:r><w:r><w:fldChar w:fldCharType="end"/></w:r>')

class WordTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.p = Path(self.tmp.name) / 'a.docx'
        xml = (f'<w:document xmlns:w="{W}"><w:body><w:p>' + field('Ref053') +
               '<w:r><w:t>,</w:t></w:r>' + field('Ref004') + '</w:p>' +
               '<w:p><w:bookmarkStart w:name="Ref053"/><w:r><w:t>[1] Pye, H. 2021 https://doi.org/10.1000/one</w:t></w:r></w:p>' +
               '<w:p><w:bookmarkStart w:name="Ref004"/><w:r><w:t>[2] Huang, R. 2025 https://doi.org/10.1000/two</w:t></w:r></w:p>' +
               '</w:body></w:document>')
        with zipfile.ZipFile(self.p,'w') as z: z.writestr('word/document.xml',xml)
        self.records = [{'id':1,'electronic_resource_number':'10.1000/one','year':'2021'},
                        {'id':2,'electronic_resource_number':'10.1000/two','year':'2025'}]
    def tearDown(self): self.tmp.cleanup()
    def test_bookmark_mapping_and_cluster(self):
        result=wc.preflight(self.p,self.records)
        self.assertEqual(result['mapping']['Ref053']['id'],1)
        self.assertEqual(result['mapping']['Ref004']['id'],2)
        out=self.p.with_name('out.docx')
        report=wc.convert(self.p,out,self.records)
        self.assertEqual(report['citation_groups'],1)
        with zipfile.ZipFile(out) as z: xml=z.read('word/document.xml').decode()
        self.assertIn('{Pye, 2021 #1; Huang, 2025 #2}',xml)
        self.assertNotIn('REF Ref053',xml)
        self.assertFalse(report['native_endnote_fields_created'])
    def test_duplicate_doi_blocks_conversion(self):
        self.records.append(dict(self.records[0],id=3))
        self.assertEqual(wc.preflight(self.p,self.records)['status'],'blocked')
        with self.assertRaises(ValueError): wc.convert(self.p,self.p.with_name('out.docx'),self.records)
        self.assertFalse(self.p.with_name('out.docx').exists())
    def test_refuses_overwrite(self):
        with self.assertRaises(ValueError): wc.convert(self.p,self.p,self.records)

if __name__ == '__main__': unittest.main()
