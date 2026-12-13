"""Real X9 integration checks on an explicitly supplied disposable library only."""
import argparse
import json
import os
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "server"))
import core

parser = argparse.ArgumentParser()
parser.add_argument("--library", required=True, help="Disposable .enl, never the production library")
parser.add_argument("--report", required=True)
args = parser.parse_args()
library = Path(args.library).resolve()
if library.name != "EndNotePluginDemo.enl":
    raise SystemExit("Integration writes are restricted to EndNotePluginDemo.enl.")
original = core.fingerprint(library)
begin = core.begin(str(library))
sid = begin["session"]
p = core.session_dir(sid)
report = {"session": sid, "initial_count": begin["record_count"], "library": str(library), "checks": {}}
meta = core.fetch_doi("10.1021/acs.estlett.6c00009")
report["metadata_source"] = meta["metadata_source"]
result = core.import_records(sid, [meta], "插件验证_真实DOI", ["HOM与SOA"])
report["import"] = result
rid = (result["imported"] + result["duplicates"])[0]["id"]
assert len(result["imported"]) == 1, "Expected a new DOI for the selected test library"
again = core.import_records(sid, [meta], "插件验证_真实DOI", ["HOM与SOA"])
assert not again["imported"] and len(again["duplicates"]) == 1
report["checks"]["doi_deduplication"] = True
core.save_enrichment(sid, [{"id": rid, "doi": meta["electronic_resource_number"],
                            "translated_title": "含氧有机分子驱动北京冬季颗粒增长和二次有机气溶胶形成"}])
assert core.acquire_source(sid, rid)["conclusions"] == "NA"
report["checks"]["missing_source_not_fabricated"] = True
new_rid = rid
rid = 57
doi = "10.1021/acs.chemrev.8b00395"
source = core.acquire_source(sid, rid, source_preference="abstract")
quote = "HOM condense on pre-existing particles and can be involved in new particle formation."
update = {"id": rid, "doi": doi,
          "translated_title": "过氧自由基参与气相自氧化生成的高氧化有机分子（HOM）：大气气溶胶的重要贡献者",
          "conclusions": "综述指出，挥发性有机化合物氧化产生的过氧自由基可通过自氧化形成高氧化有机分子（HOM）。HOM能够凝结到已有颗粒上，并可能参与新粒子形成，从而对二次有机气溶胶形成作出贡献。该摘要没有提供可用于量化贡献的统一数值。",
          "evidence_level": "abstract", "evidence": [{"source_id": source["source_id"], "quote": quote, "location": "Abstract"}],
          "limitations": "综述摘要证据；不据此推断具体前体物、环境条件或定量产率。"}
enrichment = core.save_enrichment(sid, [update], overwrite=True)
row = core.records(p, ids=[rid])[0]
assert row["translated_title"] == update["translated_title"]
assert row["custom_1"].startswith("【仅依据摘要】")
assert quote in row["research_notes"]
report["checks"]["chinese_title_and_evidence_conclusions"] = True
snapshot = core.sha(p / "data/czy/refs.MYD")
invalid = {**update, "conclusions": "Unsubstantiated conclusion", "evidence": [{"source_id": source["source_id"], "quote": "This deliberately invalid quote is not in the source.", "location": "Abstract"}]}
try:
    core.save_enrichment(sid, [invalid], overwrite=True)
except ValueError:
    pass
else:
    raise AssertionError("Fabricated evidence was accepted")
assert core.sha(p / "data/czy/refs.MYD") == snapshot
report["checks"]["fabricated_evidence_rejected_and_stage_restored"] = True
# Existing human content is preserved when an update omits overwrite.
core.save_enrichment(sid, [{**update, "translated_title": "不应覆盖的测试文字"}])
assert core.records(p, ids=[rid])[0]["translated_title"] == update["translated_title"]
report["checks"]["existing_content_preserved"] = True
# Exercise actual RIS and EndNote XML parsers with the same verified article.
ris = p / "verified.ris"
ris.write_text(f"TY  - JOUR\nTI  - {meta['title'].replace(chr(10),' ')}\nPY  - {meta['year']}\nDO  - {meta['electronic_resource_number']}\nER  - \n", encoding="utf-8")
assert not core.import_records(sid, core.parse_ris(str(ris)), "插件验证_RIS")["imported"]
import xml.etree.ElementTree as ET
root = ET.Element("xml")
record = ET.SubElement(ET.SubElement(root, "records"), "record")
ET.SubElement(record, "ref-type").text = "17"
ET.SubElement(ET.SubElement(record, "titles"), "title").text = meta["title"]
ET.SubElement(ET.SubElement(record, "dates"), "year").text = meta["year"]
ET.SubElement(record, "electronic-resource-num").text = meta["electronic_resource_number"]
xml = p / "verified.xml"
ET.ElementTree(root).write(xml, encoding="utf-8", xml_declaration=True)
assert not core.import_records(sid, core.parse_xml(str(xml)), "插件验证_XML")["imported"]
report["checks"]["ris_xml_import_and_deduplication"] = True
# The supplied library contains a genuine DOI-matched local PDF (record 63).
core.repair_metadata(sid, 63, "10.1126/sciadv.adq2348")
report["checks"]["missing_doi_repaired_with_crossref_title_match"] = True
pdf_source = core.acquire_source(sid, 63, max_chars=8000)
assert pdf_source["kind"] == "pdf" and "10.1126/sciadv.adq2348" in Path(pdf_source["text_path"]).read_text(encoding="utf-8").lower()
report["pdf_source"] = {k: v for k, v in pdf_source.items() if k != "text"}
report["checks"]["native_attached_pdf_identity_and_text"] = True
full = Path(pdf_source["text_path"]).read_text(encoding="utf-8")
start = full.index("Filtering the aerosol directly")
end = full.index("These results suggest", start)
quote_full = full[start:end].strip()
core.save_enrichment(sid, [{"id": 63, "doi": "10.1126/sciadv.adq2348", "evidence_level": "full_text",
                           "conclusions": "在本研究肺上皮细胞暴露条件下，暴露前过滤颗粒没有显著降低两种细胞模型的细胞毒性、促炎反应或氧化应激，但显著降低了老化气溶胶引起的氧化性DNA损伤。该结果提示，气相和颗粒相对不同毒性终点的贡献存在差异。",
                           "evidence": [{"source_id": pdf_source["source_id"], "quote": quote_full, "location": "PDF page 6, Discussion"}],
                           "limitations": "结论限定于论文所用车辆、尾气老化与体外细胞暴露条件；不直接外推至所有车辆或人群长期风险。"}])
assert "氧化性DNA损伤" in core.records(p, ids=[63])[0]["custom_1"]
report["checks"]["full_text_conclusions_and_page_evidence"] = True
with core.mutation(sid, "integration_attachment_prepare") as stage:
    core.bridge(stage / "data", ["UPDATE refs SET link_to_pdf='' WHERE id=63"])
attached = core.attach_pdf(sid, 63, pdf_source["source"])
assert not attached["deduplicated"]
assert core.attach_pdf(sid, 63, pdf_source["source"])["attachment"] == attached["attachment"]
report["checks"]["pdf_attachment_write_and_idempotence"] = True
with core.mutation(sid, "integration_group_test") as stage:
    group = core.assign_group(stage, "HOM与SOA", [new_rid], "科研主题")
assert group["record_ids"] == [new_rid]
report["checks"]["native_group_and_members_readback"] = True
with core.mutation(sid, "integration_full_text_group") as stage:
    core.assign_group(stage, "汽车排放老化与毒性", [63], "科研主题")
assert core.fingerprint(library) == original
report["checks"]["source_unchanged_before_commit"] = True
report["verification"] = core.verify(sid)
report["commit"] = core.commit(sid)
assert core.records(p, ids=[new_rid])[0]["title"] == meta["title"]
report["checks"]["complete_backup_and_commit_to_disposable_library"] = True
core.dump(Path(args.report), report)
print(json.dumps({"report": args.report, "session": sid, "record_id": new_rid, "record_count": report["verification"]["record_count"], "checks": report["checks"]}, ensure_ascii=False, indent=2))
