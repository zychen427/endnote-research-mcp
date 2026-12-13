"""Local EndNote tools; stdout is reserved for MCP messages."""
from __future__ import annotations
import os
import json
from pathlib import Path
import subprocess
from typing import Literal, Any
from mcp.server.fastmcp import FastMCP
from pydantic import BaseModel, ConfigDict, Field
from mcp.types import CallToolResult, TextContent, ImageContent
import core
import word_citations

mcp = FastMCP("endnote_mcp")
READ = {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False}
STAGE = {"readOnlyHint": False, "destructiveHint": False, "idempotentHint": False, "openWorldHint": False}
WRITE = {"readOnlyHint": False, "destructiveHint": True, "idempotentHint": False, "openWorldHint": False}


def _word_records(session: str) -> list[dict[str, Any]]:
    p = core.session_dir(session)
    with core.locked(p):
        total = core.count(p)
        return [r for offset in range(0, total, 500)
                for r in core.records(p, offset=offset, limit=500)]


@mcp.tool(annotations=READ)
def endnote_word_preflight(path: str, session: str) -> dict[str, Any]:
    """Inspect Word REF fields, resolve bookmark bibliography DOI against a library snapshot, and report all unmatched or ambiguous items. No document changes."""
    return word_citations.preflight(path, _word_records(session))


@mcp.tool(annotations=STAGE)
def endnote_word_prepare_cwyw(path: str, output: str, session: str) -> dict[str, Any]:
    """Create a new DOCX copy with strictly DOI-matched REF fields replaced by EndNote temporary citations. This does not create native EndNote fields; format and verify using Word CWYW with the matching library. Original bibliography is retained."""
    return word_citations.convert(path, output, _word_records(session))


class Evidence(BaseModel):
    model_config = ConfigDict(extra="forbid")
    source_id: str = Field(description="ID returned by endnote_get_source; identifies acquired text")
    quote: str = Field(min_length=1, max_length=8000, description="Exact supporting passage from the acquired text")
    location: str = Field(min_length=1, max_length=300, description="PDF page/section or Abstract")


class Enrichment(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: int = Field(gt=0)
    doi: str = ""
    translated_title: str = Field(default="", max_length=4000)
    conclusions: str = Field(default="", max_length=12000)
    evidence_level: Literal["abstract", "full_text"] | None = None
    evidence: list[Evidence] = Field(default_factory=list)
    limitations: str = ""
    keywords: list[str] = Field(default_factory=list)


class Reference(BaseModel):
    model_config = ConfigDict(extra="forbid")
    title: str = Field(min_length=1, max_length=10000)
    reference_type: Literal[0] = 0
    author: str = ""
    year: str = ""
    secondary_title: str = ""
    volume: str = ""
    number: str = ""
    pages: str = ""
    publisher: str = ""
    electronic_resource_number: str = ""
    url: str = ""
    abstract: str = ""
    keywords: str = ""
    translated_title: str = ""
    metadata_source: str = Field(min_length=1, description="Verified DOI URL, metadata API URL or import filename")


@mcp.tool(annotations=READ)
def endnote_environment() -> dict[str, Any]:
    """Inspect configured local EndNote X9 engine, library and current field labels. No live library writes."""
    import xml.etree.ElementTree as ET
    table = Path(os.environ.get("APPDATA", "")) / "EndNote/RefTypeTable.xml"
    labels = {}
    if table.is_file():
        ref = ET.parse(table).getroot().find("RefType[@id='0']")
        if ref is not None:
            labels = {f.get("id"): f.text for f in ref.findall("Fields/Field") if f.get("id") in {"25", "46", "49"}}
    return {"plugin_version": json.loads((core.PACKAGE / "plugin.json").read_text(encoding="utf-8-sig"))["version"],
            "endnote_dir": str(core.ENDNOTE), "version": core.engine_version(),
            "default_library": core.DEFAULT_LIBRARY, "state_directory": str(core.STATE),
            "field_labels": labels, "writes_require_closed_library": True,
            "supported_native_write_version": "19.1/X9", "ai_processing": "Codex model guided by the bundled Skill"}


@mcp.tool(annotations=STAGE)
def endnote_close_library(library: str = core.DEFAULT_LIBRARY) -> dict[str, Any]:
    """Save and normally close the requested active EndNote library before an authorized import/edit. Never terminate EndNote; dialogs or an active reference editor require attention. Verify file locks are released."""
    return core.close_native(library)


@mcp.tool(annotations=STAGE)
def endnote_begin_session(library: str = core.DEFAULT_LIBRARY) -> dict[str, Any]:
    """Create a complete isolated library snapshot and inspect field mapping. Save/close the target library first. Original stays untouched until commit."""
    return core.begin(library)


@mcp.tool(annotations=READ)
def endnote_list_records(session: str, ids: list[int] | None = None, offset: int = 0, limit: int = 30) -> dict[str, Any]:
    """Read original title, translated title, conclusions, DOI, abstract and attachment links in a staged library. Paginated; limit 1..500."""
    p = core.session_dir(session)
    with core.locked(p):
        rows = core.records(p, ids=ids, offset=offset, limit=limit)
        total = len(set(ids)) if ids is not None else core.count(p)
        return {"records": rows, "total": total, "offset": offset, "has_more": offset + len(rows) < total,
                "next_offset": offset + len(rows) if offset + len(rows) < total else None}


@mcp.tool(annotations={**READ, "openWorldHint": True})
def endnote_lookup_doi(doi: str) -> dict[str, Any]:
    """Resolve and verify journal metadata through Crossref, returning DOI URL and source. Network call; abstract is not guaranteed."""
    return core.fetch_doi(doi)


@mcp.tool(annotations={**STAGE, "openWorldHint": True})
def endnote_repair_metadata(session: str, record_id: int, doi: str) -> dict[str, Any]:
    """Fill missing DOI/abstract/bibliographic fields after Crossref verifies that the existing title matches the DOI title. Preserve nonempty fields and reject identity conflicts."""
    return core.repair_metadata(session, record_id, doi)


@mcp.tool(annotations={**STAGE, "openWorldHint": True})
def endnote_import_dois(session: str, dois: list[str], batch_name: str = "", topic_groups: list[str] | None = None) -> dict[str, Any]:
    """Fetch verified Crossref journal-article metadata, deduplicate and import into the staged library, creating a native batch group and optional topics. 1..200 DOIs."""
    if not 1 <= len(dois) <= 200:
        raise ValueError("Supply 1..200 DOIs.")
    items = [core.fetch_doi(doi) for doi in dois]
    return core.import_records(session, items, batch_name, topic_groups)


@mcp.tool(annotations=READ)
def endnote_preview_import(session: str, references: list[Reference] | None = None,
                           path: str = "", format: Literal["ris", "xml"] | None = None) -> dict[str, Any]:
    """Preview verified records OR a RIS/XML path and format against a staged library. No inserts or groups. Rows start at 1. Import repeats checks."""
    if references is not None:
        if path or format:
            raise ValueError("Supply references or a file, not both.")
        items = [r.model_dump() for r in references]
    else:
        if not path or not format:
            raise ValueError("File preview requires path and format.")
        items = core.parse_ris(path) if format == "ris" else core.parse_xml(path)
    return core.preview_import(session, items)


@mcp.tool(annotations=STAGE)
def endnote_import_file(session: str, path: str, format: Literal["ris", "xml"], batch_name: str = "", topic_groups: list[str] | None = None) -> dict[str, Any]:
    """Import UTF-8 RIS or EndNote XML journal articles into a staged library with duplicate checks and native batch/topic groups."""
    items = core.parse_ris(path) if format == "ris" else core.parse_xml(path)
    return core.import_records(session, items, batch_name, topic_groups)


@mcp.tool(annotations=STAGE)
def endnote_import_records(session: str, references: list[Reference], batch_name: str = "", topic_groups: list[str] | None = None) -> dict[str, Any]:
    """Import verified structured journal-article metadata with provenance. For already verified publisher/PubMed records; never synthesize missing metadata."""
    return core.import_records(session, [r.model_dump() for r in references], batch_name, topic_groups)


@mcp.tool(annotations=READ)
def endnote_list_groups(session: str) -> dict[str, Any]:
    """Read EndNote native group sets, groups, types and exact reference members from the staged library."""
    p = core.session_dir(session)
    with core.locked(p):
        return core.groups(p)


@mcp.tool(annotations=STAGE)
def endnote_assign_group(session: str, name: str, record_ids: list[int], group_set: str = "科研主题") -> dict[str, Any]:
    """Create or reuse a native custom group under a group set, add references without removing existing members, and verify read-back."""
    with core.mutation(session, "assign_group") as p:
        return core.assign_group(p, name, record_ids, group_set)


@mcp.tool(annotations=STAGE)
def endnote_get_source(session: str, record_id: int, pdf_path: str = "", max_chars: int = 45000, source_preference: Literal["auto", "abstract", "pdf"] = "auto") -> dict[str, Any]:
    """Acquire a record's verified attached PDF or stored abstract, return text and an evidence source_id. PDF identity checked against DOI; no text means conclusions must remain NA."""
    return core.acquire_source(session, record_id, pdf_path, max_chars, source_preference)


@mcp.tool(annotations=READ)
def endnote_read_source(session: str, source_id: str, offset: int = 0, limit: int = 30000) -> dict[str, Any]:
    """Read another bounded portion of previously acquired text, including page markers, when the first source response was truncated."""
    p = core.session_dir(session)
    ledger = core.load(p / "evidence.json")
    if source_id not in ledger or not 1 <= limit <= 100000 or offset < 0:
        raise ValueError("Unknown source ID or invalid text bounds.")
    text = Path(ledger[source_id]["text_path"]).read_text(encoding="utf-8")
    return {"source_id": source_id, "text": text[offset:offset+limit], "offset": offset, "total_chars": len(text), "has_more": offset+limit < len(text)}


@mcp.tool(annotations=STAGE)
def endnote_attach_pdf(session: str, record_id: int, path: str) -> dict[str, Any]:
    """Copy a local PDF into the staged EndNote attachment folder and store an internal-pdf link. Extraction separately checks DOI identity."""
    return core.attach_pdf(session, record_id, path)


@mcp.tool(annotations=STAGE)
def endnote_save_enrichment(session: str, updates: list[Enrichment], overwrite: bool = False) -> dict[str, Any]:
    """Write Chinese title to Translated Title and supported conclusions to Custom 1, with evidence/limitations in Research Notes. Preserve existing content by default; exact evidence quotes must exist in an acquired source."""
    return core.save_enrichment(session, [u.model_dump() for u in updates], overwrite)


@mcp.tool(annotations=STAGE)
def endnote_verify_session(session: str) -> dict[str, Any]:
    """Check MyISAM integrity, refs/refs_ext consistency, native group members and staged database/.Data hashes; verify archive hashes when .enl is ZIP-backed. Does not prove a native UI open."""
    return core.verify(session)


@mcp.tool(annotations=WRITE)
def endnote_commit_session(session: str) -> dict[str, Any]:
    """Commit an authorized, verified staged update to its original closed library. Complete hashed backup, concurrent-change check and recovery marker are mandatory. Native EndNote reopen must be checked afterward."""
    return core.commit(session)


@mcp.tool(annotations=WRITE)
def endnote_restore_backup(backup_library: str, target_library: str) -> dict[str, Any]:
    """Restore a plugin-created complete backup to a closed library, preserving a full pre-restore rescue copy. Use only when restoration is requested."""
    return core.restore_backup(backup_library, target_library)


@mcp.tool(annotations=STAGE)
def endnote_inspect_native(library: str, scroll_groups_bottom: bool = False) -> CallToolResult:
    """Verify the requested active EndNote library, read its native reference-list text and return a window screenshot. Optional scrolling reveals bottom group sets. Inspect the screenshot to confirm native group labels/member counts."""
    import base64
    import json
    result = core.inspect_native(library, scroll_groups_bottom)
    return CallToolResult(content=[TextContent(type="text", text=json.dumps(result, ensure_ascii=False)),
                                   ImageContent(type="image", mimeType="image/png", data=base64.b64encode(Path(result["screenshot"]).read_bytes()).decode())],
                          structuredContent=result)


@mcp.tool(annotations=STAGE)
def endnote_open_library(path: str) -> dict[str, Any]:
    """Open a requested original or staged .enl in native EndNote for inspection. This launches the app; successful launch alone is not a verified UI open."""
    library = core.library_path(path)
    subprocess.Popen([str(core.ENDNOTE / "EndNote.exe"), str(library)], creationflags=0x08000000)
    return {"requested_library": str(library), "status": "launch_requested", "native_open_verified": False}


if __name__ == "__main__":
    mcp.run(transport="stdio")

