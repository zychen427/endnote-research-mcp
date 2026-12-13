"""EndNote X9 adapter. Always edit a complete staged copy; never SQL on the live library."""
from __future__ import annotations

import contextlib
import ctypes
import datetime as dt
import hashlib
import html
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import time
import urllib.parse
import urllib.request
import uuid
import xml.etree.ElementTree as ET
import zipfile

PACKAGE = Path(__file__).resolve().parents[1]
STATE = Path(os.environ.get("ENDNOTE_RESEARCH_STATE", str(Path.home() / ".endnote-research")))
ENDNOTE = Path(os.environ.get("ENDNOTE_DIR", r"D:\Software\Endnote"))
DEFAULT_LIBRARY = os.environ.get("ENDNOTE_LIBRARY", r"C:\EndNoteResearch\Library.enl")
PS32 = Path(os.environ.get("WINDIR", r"C:\Windows")) / "SysWOW64/WindowsPowerShell/v1.0/powershell.exe"
FIELDS = ["id", "reference_type", "title", "translated_title", "author", "year", "secondary_title",
          "electronic_resource_number", "abstract", "custom_1", "research_notes", "keywords", "url", "link_to_pdf", "text_styles"]
STYLE_IDS = {"translated_title": 46, "custom_1": 25, "research_notes": 49, "keywords": 15,
             "title": 4, "author": 2, "secondary_title": 6, "abstract": 18, "url": 20}
TEXT_COLUMNS = {"title", "author", "year", "secondary_title", "volume", "number", "pages", "publisher",
                "abstract", "keywords", "url", "electronic_resource_number", "translated_title"}


def dump(path: Path, obj):
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(path.name + ".tmp")
    temp.write_text(json.dumps(obj, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(temp, path)


def load(path: Path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def sha(path: Path):
    with path.open("rb") as stream:
        h = hashlib.sha256()
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            h.update(block)
    return h.hexdigest()


def data_path(library: Path):
    return library.with_suffix(".Data")


def library_path(value: str):
    p = Path(value).resolve(strict=True)
    if p.suffix.lower() != ".enl" or not (data_path(p) / "rdb/refs.frm").is_file():
        raise ValueError("Expected an EndNote X9 .enl library with its complete .Data/rdb directory.")
    # Explicitly reject symlinks/junctions at the replace boundary.
    if p.is_symlink() or data_path(p).is_symlink() or (data_path(p).stat().st_file_attributes & 0x400):
        raise ValueError("Library and .Data must be ordinary paths, not junctions or symlinks.")
    return p


def closed(library: Path):
    """Windows exclusive-open probe. Refuse a library opened by EndNote or another writer."""
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.CreateFileW.argtypes = [ctypes.c_wchar_p, ctypes.c_ulong, ctypes.c_ulong, ctypes.c_void_p,
                                  ctypes.c_ulong, ctypes.c_ulong, ctypes.c_void_p]
    kernel.CreateFileW.restype = ctypes.c_void_p
    kernel.CloseHandle.argtypes = [ctypes.c_void_p]
    for p in [library, data_path(library) / "rdb/refs.MYD", data_path(library) / "rdb/misc.MYD"]:
        h = kernel.CreateFileW(str(p), 0x80000000, 0, None, 3, 0, None)
        if h == ctypes.c_void_p(-1).value:
            raise RuntimeError(f"Library is unavailable or open in EndNote: {p}. Save and close that library, then retry. Windows error {ctypes.get_last_error()}.")
        kernel.CloseHandle(h)


def fingerprint(library: Path):
    result = {".enl": sha(library)}
    root = data_path(library)
    for p in sorted(root.rglob("*")):
        if p.is_file():
            result[p.relative_to(root).as_posix()] = sha(p)
    return result


def engine_version():
    result = subprocess.run([str(PS32), "-NoProfile", "-Command",
                             f"(Get-Item -LiteralPath '{str(ENDNOTE / 'EndNote.exe').replace(chr(39), chr(39)*2)}').VersionInfo.FileVersion"],
                            capture_output=True, text=True, timeout=20, creationflags=0x08000000)
    version = result.stdout.strip()
    if not version.startswith("19.1."):
        raise RuntimeError(f"Native database writes are validated only on EndNote 19.1/X9; found {version!r}.")
    return version


def sqltext(value):
    # Hex literals avoid escaping, SQL modes, embedded NULs and encoding ambiguity.
    s = str(value or "")
    if any(ord(c) > 0xFFFF for c in s):
        raise ValueError("EndNote X9's utf8 database cannot store four-byte Unicode characters.")
    return "CONVERT(X'" + s.encode("utf-8").hex() + "' USING utf8)"


def sqlblob(value: bytes):
    return "X'" + value.hex() + "'"


def bridge(db: Path, queries: list[str]):
    # No MCP tool accepts SQL. This private bridge consumes only generated statements.
    if not str(db).isascii():
        raise ValueError("The embedded X9 engine requires an ASCII staging path. Set ENDNOTE_RESEARCH_STATE to an ASCII directory.")
    task = db.parent / ("query-" + uuid.uuid4().hex)
    request, output = task.with_suffix(".request.json"), task.with_suffix(".result.json")
    dump(request, {"queries": queries})
    try:
        result = subprocess.run([str(PS32), "-NoProfile", "-ExecutionPolicy", "Bypass", "-File",
                                 str(PACKAGE / "server/bridge.ps1"), "-DataDir", str(db), "-Database", "czy",
                                 "-Request", str(request), "-Output", str(output), "-InstallDirectory", str(ENDNOTE)],
                                capture_output=True, timeout=90, creationflags=0x08000000)
        if result.returncode or not output.exists():
            err = result.stderr.decode("utf-8", "replace") or result.stdout.decode("utf-8", "replace")
            raise RuntimeError(f"EndNote engine operation failed (exit {result.returncode}); staged files will be restored. " + err[:1600])
        return load(output)["results"]
    finally:
        request.unlink(missing_ok=True)
        output.unlink(missing_ok=True)


def session_dir(session: str):
    if not re.fullmatch(r"[0-9a-f]{32}", session):
        raise ValueError("Invalid session ID.")
    p = STATE / "sessions" / session
    if not (p / "session.json").is_file():
        raise ValueError("Session not found. Call endnote_begin_session first.")
    return p


@contextlib.contextmanager
def locked(p: Path):
    lock = p / ".lock"
    try:
        fd = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
    except FileExistsError:
        raise RuntimeError("A session operation is already running. Retry when it finishes; an abandoned .lock requires manual inspection.")
    try:
        os.write(fd, str(os.getpid()).encode())
        yield
    finally:
        os.close(fd)
        lock.unlink(missing_ok=True)


def records(p: Path, ids: list[int] | None = None, offset=0, limit=30):
    if not 1 <= limit <= 500 or offset < 0:
        raise ValueError("limit must be 1..500; offset must be nonnegative.")
    where = ""
    if ids is not None:
        if not ids:
            return []
        where = " WHERE id IN (" + ",".join(str(valid_id(i)) for i in ids) + ")"
    rows = bridge(p / "data", ["SELECT " + ",".join(FIELDS) + " FROM refs" + where + f" ORDER BY id LIMIT {offset},{limit}"])[0]["rows"]
    return [dict(zip(FIELDS, row)) for row in rows]


def valid_id(value):
    if isinstance(value, bool) or not isinstance(value, int) or not 0 < value < 2**32:
        raise ValueError("Record IDs must be positive 32-bit integers.")
    return value


def add_style(styles: str, fields):
    root = ET.fromstring(styles) if styles else ET.Element("record")
    for field in fields:
        fid = str(STYLE_IDS[field])
        if root.find(f"field[@id='{fid}']") is None:
            element = ET.SubElement(root, "field", {"id": fid})
            ET.SubElement(element, "run", {"charset": "134", "start": "0"})
    return ET.tostring(root, encoding="unicode", short_empty_elements=True)


def library_format(path: Path):
    # X9 also creates an empty .enl marker backed by the sibling .Data directory.
    if path.stat().st_size == 0:
        return "data_directory"
    if zipfile.is_zipfile(path):
        return "zip_archive"
    raise ValueError("Unsupported nonempty .enl format; refusing to alter this library.")


def archive_sync(p: Path):
    stage = p / "library.enl"
    kind = library_format(stage)
    rdb = p / "library.Data/rdb"
    for f in (p / "data/czy").iterdir():
        if f.is_file():
            shutil.copy2(f, rdb / f.name)
    if kind == "data_directory":
        return kind
    temp = p / "library.new.enl"
    with zipfile.ZipFile(stage) as src, zipfile.ZipFile(temp, "w", zipfile.ZIP_DEFLATED) as dest:
        for info in src.infolist():
            member = Path(info.filename)
            if member.name != info.filename:
                raise ValueError("Unexpected X9 archive path.")
            replacement = rdb / info.filename
            dest.writestr(info, replacement.read_bytes() if replacement.is_file() else src.read(info))
    os.replace(temp, stage)
    with zipfile.ZipFile(stage) as z:
        if z.read("refs.MYD") != (rdb / "refs.MYD").read_bytes():
            raise RuntimeError("Archive/data mismatch.")
    return kind


def begin(library=DEFAULT_LIBRARY):
    engine_version()
    source = library_path(library)
    closed(source)
    kind = library_format(source)
    original = fingerprint(source)
    sid = uuid.uuid4().hex
    p = STATE / "sessions" / sid
    p.mkdir(parents=True)
    shutil.copy2(source, p / "library.enl")
    shutil.copytree(data_path(source), p / "library.Data")
    if fingerprint(source) != original:
        raise RuntimeError("Library changed during snapshot. Close it and begin a new session.")
    shutil.copytree(p / "library.Data/rdb", p / "data/czy")
    state = {"id": sid, "library": str(source), "fingerprint": original, "status": "staged",
             "created": dt.datetime.now(dt.timezone.utc).isoformat(), "revision": 0, "events": []}
    dump(p / "session.json", state)
    schema = bridge(p / "data", ["SHOW TABLES", "DESCRIBE refs", "DESCRIBE misc"])
    if not {"refs", "refs_ext", "misc"}.issubset({r[0] for r in schema[0]["rows"]}):
        raise ValueError("Unsupported library schema.")
    if not set(FIELDS).issubset({r[0] for r in schema[1]["rows"]}):
        raise ValueError("Unsupported reference schema.")
    if [r[0] for r in schema[2]["rows"]] != ["code", "subcode", "code_name", "subcode_name", "value"]:
        raise ValueError("Unsupported native group schema.")
    return {"session": sid, "library": str(source), "stage_library": str(p / "library.enl"),
            "record_count": count(p), "library_format": kind, "field_mapping": {"中文标题": "translated_title (46)", "主要结论": "custom_1 (25)", "证据与限制": "research_notes (49)"}}


def count(p: Path):
    return int(bridge(p / "data", ["SELECT COUNT(*) FROM refs"])[0]["rows"][0][0])


@contextlib.contextmanager
def mutation(session: str, event: str):
    p = session_dir(session)
    with locked(p):
        state = load(p / "session.json")
        if state["status"] != "staged":
            raise ValueError("Session is no longer writable. Begin a new session.")
        backup = p / "rollback" / uuid.uuid4().hex
        shutil.copytree(p / "data", backup / "data")
        # Attachments can be read-only and large. Operations never edit existing PDF bytes.
        # Snapshot database files and the attachment inventory rather than copying all PDFs.
        shutil.copytree(p / "library.Data/rdb", backup / "rdb")
        inventory = {f.relative_to(p / "library.Data").as_posix() for f in (p / "library.Data").rglob("*") if f.is_file()}
        shutil.copy2(p / "library.enl", backup / "library.enl")
        try:
            yield p
            archive_sync(p)
            state["revision"] += 1
            state["events"].append({"action": event, "time": dt.datetime.now(dt.timezone.utc).isoformat()})
            dump(p / "session.json", state)
        except BaseException:
            shutil.copytree(backup / "data", p / "data", dirs_exist_ok=True)
            shutil.copytree(backup / "rdb", p / "library.Data/rdb", dirs_exist_ok=True)
            shutil.copy2(backup / "library.enl", p / "library.enl")
            # Remove new files created by a failed attachment operation.
            for target in [p / "data", p / "library.Data"]:
                for f in target.rglob("*"):
                    existed = ((backup / "data" / f.relative_to(target)).exists() if target.name == "data"
                               else f.relative_to(target).as_posix() in inventory)
                    if f.is_file() and not existed:
                        if f.stat().st_file_attributes & 1:
                            f.chmod(0o666)
                        f.unlink()
            raise


def misc(p: Path):
    rows = bridge(p / "data", ["SELECT code,subcode,code_name,HEX(value) FROM misc WHERE code IN (15,16,17,18)"])[0]["rows"]
    return {(int(row[0]), int(row[1])): {"name": row[2], "value": bytes.fromhex(row[3])} for row in rows}


def members_decode(blob: bytes):
    import struct
    if len(blob) < 8 or blob[:4] != b"\x00\x00\x00\x02":
        raise ValueError("Unsupported group membership encoding.")
    n = struct.unpack_from("<I", blob, 4)[0]
    if len(blob) != 8 + 4 * n:
        raise ValueError("Invalid group member count.")
    return list(struct.unpack_from(f"<{n}I", blob, 8)) if n else []


def members_encode(ids):
    import struct
    unique = sorted({valid_id(i) for i in ids})
    return b"\x00\x00\x00\x02" + struct.pack("<I", len(unique)) + (struct.pack(f"<{len(unique)}I", *unique) if unique else b"")


def groups(p: Path):
    values = misc(p)
    sets = []
    for (code, sub), item in values.items():
        if code == 17:
            root = ET.fromstring(item["value"])
            sets.append({"name": root.findtext("ids/name"), "uuid": root.findtext("ids/id"),
                         "members": [e.text for e in root.findall("members/member")]})
    result = []
    for (code, sub), item in values.items():
        if code == 15:
            root = ET.fromstring(item["value"])
            guid = root.findtext("ids/id")
            ids = members_decode(values.get((16, sub), {"value": members_encode([])})["value"])
            result.append({"id": sub, "uuid": guid, "name": root.findtext("ids/name"),
                           "type": root.findtext("rules/rule"), "record_ids": ids,
                           "group_sets": [s["name"] for s in sets if guid in s["members"]]})
    return {"groups": result, "group_sets": sets}


def xml_spec(kind, name):
    root = ET.Element(kind, {"version": "1"})
    ids = ET.SubElement(root, "ids")
    ET.SubElement(ids, "id").text = str(uuid.uuid4()).upper()
    ET.SubElement(ids, "name").text = name
    times = ET.SubElement(root, "times")
    for tag in ["created", "modified"]:
        ET.SubElement(times, tag, {"format": "UTC"}).text = str(int(time.time()))
    if kind == "group":
        ET.SubElement(ET.SubElement(root, "rules"), "rule").text = "TYPE;3"
    else:
        ET.SubElement(root, "members", {"complex": "true"})
    return root


def xml_bytes(root):
    return ET.tostring(root, encoding="utf-8", xml_declaration=True)


def misc_upsert(code, sub, name, blob):
    return f"REPLACE INTO misc (code,subcode,code_name,subcode_name,value) VALUES ({code},{sub},{sqltext(name)},'',{sqlblob(blob)})"


def assign_group(p, name, ids, group_set="科研主题"):
    if not name.strip() or not group_set.strip() or len(name) > 200 or len(group_set) > 200:
        raise ValueError("Group and group set names must contain 1..200 characters.")
    ids = sorted({valid_id(i) for i in ids})
    if {int(r["id"]) for r in records(p, ids=ids, limit=500)} != set(ids):
        raise ValueError("Some group members do not exist, or more than 500 IDs supplied.")
    values = misc(p)
    matches = []
    for (code, sub), value in values.items():
        if code == 17:
            root = ET.fromstring(value["value"])
            if root.findtext("ids/name") == group_set:
                matches.append((sub, root))
    if len(matches) > 1:
        raise ValueError("Ambiguous group set name; rename or choose another name.")
    queries = []
    if matches:
        set_sub, set_xml = matches[0]
    else:
        set_sub = max([s for c, s in values if c == 17] + [0]) + 1
        set_xml = xml_spec("groupset", group_set)
        setlist = ET.fromstring(values[(18, 0)]["value"]) if (18, 0) in values else ET.fromstring('<setlist version="1"><sets/></setlist>')
        ET.SubElement(setlist.find("sets"), "set", {"collapsed": "false"}).text = set_xml.findtext("ids/id")
        queries.append(misc_upsert(18, 0, "GroupsetList", xml_bytes(setlist)))
    parent_members = [el.text for el in set_xml.findall("members/member")]
    group_match = []
    for (code, sub), value in values.items():
        if code == 15:
            root = ET.fromstring(value["value"])
            if root.findtext("ids/name") == name and root.findtext("ids/id") in parent_members:
                group_match.append((sub, root))
    if len(group_match) > 1:
        raise ValueError("Ambiguous group name within group set.")
    if group_match:
        sub, root = group_match[0]
        if root.findtext("rules/rule") != "TYPE;3":
            raise ValueError("Only custom/manual groups support membership writes.")
        prior = members_decode(values[(16, sub)]["value"])
    else:
        sub = max([s for c, s in values if c == 15] + [0]) + 1
        root = xml_spec("group", name)
        prior = []
        ET.SubElement(set_xml.find("members"), "member").text = root.findtext("ids/id")
    root.find("times/modified").text = str(int(time.time()))
    set_xml.find("times/modified").text = str(int(time.time()))
    combined = sorted(set(prior + ids))
    queries += [misc_upsert(15, sub, "GroupSpec", xml_bytes(root)), misc_upsert(16, sub, "GroupRecList", members_encode(combined)),
                misc_upsert(17, set_sub, "GroupsetSpec", xml_bytes(set_xml))]
    bridge(p / "data", queries)
    verified = next(g for g in groups(p)["groups"] if g["id"] == sub)
    if verified["record_ids"] != combined or group_set not in verified["group_sets"]:
        raise RuntimeError("Group read-back failed.")
    return verified


def normalize_doi(value):
    s = re.sub(r"^doi:\s*", "", str(value or "").strip(), flags=re.I)
    if re.match(r"^https?://(?:dx\.)?doi\.org/", s, re.I):
        s = urllib.parse.urlsplit(s).path[1:]
    s = urllib.parse.unquote(s, errors="strict")
    s = re.sub(r"^(?:https?://(?:dx\.)?doi\.org/|doi:\s*)", "", s, flags=re.I).strip()
    if s and not re.fullmatch(r"10\.\d{4,9}/\S+", s, re.I):
        raise ValueError("Invalid DOI.")
    return s.lower()


def clean_text(value):
    return html.unescape(re.sub(r"<[^>]+>", " ", str(value or ""))).strip()


def fetch_doi(doi):
    doi = normalize_doi(doi)
    if not doi:
        raise ValueError("DOI is required.")
    endpoint = "https://api.crossref.org/works/" + urllib.parse.quote(doi, safe="")
    req = urllib.request.Request(endpoint, headers={"User-Agent": "EndNoteResearch/0.1.9 (local research metadata client)", "Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=30) as response:
        item = json.loads(response.read(5 * 1024 * 1024))["message"]
    if normalize_doi(item.get("DOI")) != doi:
        raise ValueError("Crossref returned a different DOI.")
    dates = item.get("published", item.get("issued", {})).get("date-parts", [[]])[0]
    return {"title": clean_text((item.get("title") or [""])[0]), "author": "\r".join(
        (a.get("family", "") + ", " + a.get("given", "")).strip(", ") or a.get("name", "") for a in item.get("author", [])),
        "year": str(dates[0]) if dates else "", "secondary_title": clean_text((item.get("container-title") or [""])[0]),
        "volume": item.get("volume", ""), "number": item.get("issue", ""), "pages": item.get("page", ""),
        "publisher": clean_text(item.get("publisher", "")), "abstract": clean_text(item.get("abstract")),
        "electronic_resource_number": doi, "url": "https://doi.org/" + doi,
        "metadata_source": endpoint, "crossref_type": item.get("type"), "reference_type": 0 if item.get("type") == "journal-article" else None}


def parse_ris(path: str):
    content = Path(path).read_text(encoding="utf-8-sig")
    parsed, tags, current = [], {}, None
    for line in content.splitlines():
        match = re.match(r"^([A-Z0-9]{2})\s{2}-\s?(.*)$", line)
        if match:
            tag, value = match.groups()
            value = value.strip()
            if tag == "TY":
                if tags:
                    raise ValueError("RIS record missing ER separator.")
                tags = {tag: [value]}
            elif tag == "ER":
                if tags.get("TY", [""])[0] not in {"JOUR", "EJOUR"}:
                    raise ValueError("This X9 adapter currently imports journal articles only.")
                first = lambda *keys: next((tags[k][0] for k in keys if tags.get(k)), "")
                parsed.append({"title": first("TI", "T1"), "author": "\r".join(tags.get("AU", tags.get("A1", []))),
                               "year": first("PY", "Y1")[:4], "secondary_title": first("JO", "JF", "T2"), "volume": first("VL"),
                               "number": first("IS"), "pages": first("SP") + ("-" + first("EP") if first("EP") else ""),
                               "electronic_resource_number": normalize_doi(first("DO")), "url": first("UR"),
                               "abstract": first("AB", "N2"), "keywords": "\r".join(tags.get("KW", [])), "reference_type": 0,
                               "metadata_source": str(Path(path).resolve())})
                tags, current = {}, None
            else:
                tags.setdefault(tag, []).append(value)
            current = tag
        elif line.strip() and current and current in tags:
            tags[current][-1] += "\n" + line.strip()
    if tags:
        raise ValueError("RIS record missing final ER separator.")
    if not parsed:
        raise ValueError("No UTF-8 RIS journal articles found.")
    return parsed


def parse_xml(path: str):
    root = ET.parse(path).getroot()
    result = []
    for row in root.findall(".//records/record"):
        def text(key):
            el = row.find(key)
            return "".join(el.itertext()) if el is not None else ""
        rt = row.find("ref-type")
        if rt is not None and (rt.text or "").strip() not in {"", "17"}:
            raise ValueError("Only EndNote XML journal articles (ref-type 17) are supported.")
        result.append({"title": text("titles/title"), "translated_title": text("titles/translated-title"),
                       "author": "\r".join("".join(el.itertext()) for el in row.findall("contributors/authors/author")),
                       "year": text("dates/year"), "secondary_title": text("titles/secondary-title"), "volume": text("volume"),
                       "number": text("number"), "pages": text("pages"), "abstract": text("abstract"), "url": text("urls/related-urls/url"),
                       "electronic_resource_number": normalize_doi(text("electronic-resource-num")), "reference_type": 0,
                       "metadata_source": str(Path(path).resolve())})
    if not result:
        raise ValueError("No EndNote XML records found.")
    return result


def title_key(title):
    import unicodedata
    return re.sub(r"\W+", "", unicodedata.normalize("NFKC", title).casefold())


def pdf_identity(text, title, doi):
    # Require both identifiers before the bibliography, within the first two pages.
    front = re.split(r"\[PDF page 3\]|^\s*(?:references(?: and notes)?|bibliography|参考文献)\s*$",
                     text, maxsplit=1, flags=re.I | re.M)[0]
    key = title_key(title)
    if not doi or not key or key not in title_key(front):
        return False
    token = re.escape(normalize_doi(doi))
    return bool(re.search(r"(?<![\w.])" + token + r"(?=$|\s|[.,;:)\]]+(?:\s|$)|[?#])", front, re.I))


def repair_metadata(session, record_id, doi):
    metadata = fetch_doi(doi)
    if metadata["reference_type"] != 0:
        raise ValueError("Only verified journal-article metadata is supported.")
    with mutation(session, "repair_metadata") as p:
        rows = records(p, ids=[valid_id(record_id)])
        if not rows:
            raise ValueError("Record not found.")
        current = rows[0]
        if title_key(current["title"]) != title_key(metadata["title"]):
            raise ValueError("Existing title does not match Crossref's DOI title. Resolve identity before repairing metadata.")
        old_doi = normalize_doi(current["electronic_resource_number"])
        if old_doi and old_doi != metadata["electronic_resource_number"]:
            raise ValueError("Existing DOI conflicts with the requested DOI.")
        values = {col: str(metadata.get(col, "")) for col in TEXT_COLUMNS
                  if col in current and not current[col] and metadata.get(col)}
        if values:
            assignments = [f"{col}={sqltext(value)}" for col, value in values.items()]
            bridge(p / "data", ["UPDATE refs SET " + ",".join(assignments) + f" WHERE id={record_id}",
                                f"UPDATE refs_ext SET reserved2={int(time.time())} WHERE refs_id={record_id}"])
        verified = records(p, ids=[record_id])[0]
        if normalize_doi(verified["electronic_resource_number"]) != metadata["electronic_resource_number"]:
            raise RuntimeError("Repaired DOI read-back failed.")
        return {"record_id": record_id, "filled_fields": list(values), "doi": metadata["electronic_resource_number"], "metadata_source": metadata["metadata_source"]}


def plan_import(existing, items):
    """Use record IDs for stored rows and input positions for pending inserts."""
    if not 1 <= len(items) <= 200:
        raise ValueError("Import 1..200 journal articles per batch.")
    by_doi, by_title = {}, {}

    def index(row, target):
        raw = row.get("electronic_resource_number") or ""
        try:
            doi = normalize_doi(raw)
        except ValueError:
            doi = None
        title = title_key(row["title"])
        year = str(row.get("year") or "").strip()
        entry = (target, doi, title)
        if doi:
            by_doi.setdefault(doi, []).append(entry)
        if title:
            by_title.setdefault((title, year), []).append(entry)

    for row in existing:
        index(row, {"id": int(row["id"])})
    result = []
    for i, item in enumerate(items, 1):
        row = {"row": i, "title": item.get("title") or ""}
        result.append(row)
        try:
            title = title_key(row["title"])
            if not title or item.get("reference_type", 0) != 0:
                raise ValueError("A journal article with a usable title is required.")
            for col in TEXT_COLUMNS:
                sqltext(item.get(col, ""))
            doi = normalize_doi(item.get("electronic_resource_number"))
            row["doi"] = doi
            year = str(item.get("year") or "").strip()
            exact = by_doi.get(doi, [])
            matches = exact or by_title.get((title, year), [])
            if len(matches) > 1:
                raise ValueError("Multiple records match.")
            if matches:
                target, old_doi, old_title = matches[0]
                if exact and old_title != title:
                    raise ValueError("Same DOI but different title.")
                if not exact and (old_doi is None or (doi and old_doi and doi != old_doi)):
                    raise ValueError("Same title/year but conflicting or invalid DOI.")
                row.update(action="duplicate", **target)
            else:
                row.update(action="insert")
                index(item, {"same_as_row": i})
        except ValueError as exc:
            row.update(action="conflict", reason=str(exc))
    totals = {k: sum(r["action"] == k for r in result) for k in ("insert", "duplicate", "conflict")}
    return {"rows": result, "counts": totals, "can_import": not totals["conflict"]}


def _identities(p):
    # Avoid reading abstracts, notes and attachment links for duplicate detection.
    fields = ("id", "title", "year", "electronic_resource_number")
    offset = 0
    while True:
        query = "SELECT " + ",".join(fields) + f" FROM refs ORDER BY id LIMIT {offset},500"
        page = bridge(p / "data", [query])[0]["rows"]
        yield from (dict(zip(fields, row)) for row in page)
        if len(page) < 500:
            break
        offset += 500


def preview_import(session, items):
    p = session_dir(session)
    with locked(p):
        if load(p / "session.json")["status"] != "staged":
            raise ValueError("Begin a new staged session.")
        return plan_import(_identities(p), items)


def import_records(session, items, batch_name="", topic_groups=None):
    with mutation(session, "import_records") as p:
        plan = plan_import(_identities(p), items)
        if not plan["can_import"]:
            raise ValueError("; ".join(f"Row {r['row']}: {r['reason']}" for r in plan["rows"] if r["action"] == "conflict"))
        imported, duplicates, inserted_ids = [], [], {}
        for item, row in zip(items, plan["rows"]):
            doi = row["doi"]
            if row["action"] == "duplicate":
                rid = row["id"] if "id" in row else inserted_ids[row["same_as_row"]]
                duplicates.append({"id": rid, "title": item["title"], "doi": doi})
                continue
            values = {col: str(item.get(col, "") or "") for col in sorted(TEXT_COLUMNS)}
            values["electronic_resource_number"] = doi
            values["year"] = values["year"].strip()
            styles = add_style("", [c for c in STYLE_IDS if values.get(c)])
            cols = list(values) + ["reference_type", "text_styles"]
            vals = [sqltext(v) for v in values.values()] + ["0", sqltext(styles)]
            queries = ["INSERT INTO refs (" + ",".join(cols) + ") VALUES (" + ",".join(vals) + ")", "SELECT LAST_INSERT_ID()"]
            rid = int(bridge(p / "data", queries)[1]["rows"][0][0])
            now = int(time.time())
            bridge(p / "data", [f"INSERT INTO refs_ext (refs_id,reference_type2,enw_record_id,enw_db_id,record_properties,reserved1,reserved2,reserved5) VALUES ({rid},0,0,'',{sqltext('<xml><record-properties><collections_d/></record-properties></xml>')},{now},{now},'0')"])
            imported.append({"id": rid, "title": item["title"], "doi": doi, "metadata_source": item.get("metadata_source", "")})
            inserted_ids[row["row"]] = rid
        ids = [r["id"] for r in imported + duplicates]
        batch_name = batch_name or ("导入_" + dt.datetime.now().strftime("%Y%m%d_%H%M%S") + "_" + session[:6])
        made_groups = [assign_group(p, batch_name, ids, "导入批次")]
        for name in topic_groups or []:
            made_groups.append(assign_group(p, name, ids))
        # Invalidate X9's stored sorted-record cache after insertion.
        if imported:
            bridge(p / "data", ["DELETE FROM misc WHERE code IN (8,12)"])
        actual = records(p, ids=ids, limit=500)
        if len(actual) != len(set(ids)):
            raise RuntimeError("Import read-back failed.")
        report = {"imported": imported, "duplicates": duplicates, "groups": made_groups, "record_count": count(p)}
        dump(p / "last_import.json", report)
        return report


def save_enrichment(session, updates, overwrite=False):
    if not 1 <= len(updates) <= 200:
        raise ValueError("Enrich 1..200 references per call.")
    with mutation(session, "enrich_records") as p:
        ids = [valid_id(u["id"]) for u in updates]
        if len(ids) != len(set(ids)):
            raise ValueError("Duplicate update IDs.")
        existing = {int(r["id"]): r for r in records(p, ids=ids, limit=500)}
        queries, expected = [], {}
        for update in updates:
            rid = update["id"]
            if rid not in existing:
                raise ValueError(f"Record {rid} does not exist.")
            current = existing[rid]
            if update.get("conclusions") and int(current["reference_type"]) != 0:
                raise ValueError("Custom 1 conclusion writes are verified only for journal-article records (reference_type 0).")
            doi = normalize_doi(update.get("doi"))
            if doi and normalize_doi(current["electronic_resource_number"]) != doi:
                raise ValueError("DOI/record identity mismatch.")
            values = {}
            if update.get("translated_title"):
                values["translated_title"] = update["translated_title"]
            if update.get("conclusions"):
                if not doi:
                    raise ValueError("A verified DOI is required for conclusion writes in this release.")
                evidence = update.get("evidence", [])
                if not evidence or update.get("evidence_level") not in {"abstract", "full_text"}:
                    raise ValueError("Conclusions require evidence quotes, locations and an abstract/full_text evidence level.")
                checked = []
                # Evidence must be drawn from a source acquired by this session, not merely a supplied URL.
                ledger_path = p / "evidence.json"
                ledger = load(ledger_path) if ledger_path.exists() else {}
                for e in evidence:
                    quote, location = str(e.get("quote", "")).strip(), str(e.get("location", "")).strip()
                    source_id = e.get("source_id", "")
                    source = ledger.get(source_id)
                    if not source or source["record_id"] != rid or not quote or not location:
                        raise ValueError("Evidence must cite an acquired source_id, matching record, quote and location.")
                    normalize = lambda s: re.sub(r"\s+", " ", s).strip().casefold()
                    if sha(Path(source["text_path"])) != source["sha256"]:
                        raise ValueError("Acquired evidence text changed after extraction; reacquire the source.")
                    source_text = Path(source["text_path"]).read_text(encoding="utf-8")
                    if normalize(quote) not in normalize(source_text):
                        raise ValueError("Evidence quote was not found in the acquired source text.")
                    if update["evidence_level"] == "full_text" and source["kind"] != "pdf":
                        raise ValueError("Full-text conclusions require a PDF source.")
                    if source["kind"] == "pdf" and not pdf_identity(source_text, current["title"], doi):
                        raise ValueError("PDF identity mismatch: the article title must appear on its first two pages, and the verified DOI must occur in the source.")
                    if source["kind"] == "pdf":
                        page_match = re.search(r"(?:PDF\s*page\s*|第\s*)(\d+)", location, re.I)
                        if not page_match:
                            raise ValueError("PDF evidence location must include 'PDF page N' or '第 N 页'.")
                        page_marker = f"[PDF page {int(page_match.group(1))}]"
                        if page_marker not in source_text:
                            raise ValueError("Cited PDF page does not exist.")
                        page_text = source_text.split(page_marker, 1)[1].split("[PDF page ", 1)[0]
                        if normalize(quote) not in normalize(page_text):
                            raise ValueError("Evidence quote was not found on the cited PDF page.")
                    checked.append({**e, "source": source["source"], "sha256": source["sha256"]})
                conclusion = str(update["conclusions"])
                if update["evidence_level"] == "abstract":
                    conclusion = "【仅依据摘要】" + conclusion
                values["custom_1"] = conclusion
                evidence_note = {"plugin": "EndNote科研管理", "doi": "https://doi.org/" + doi,
                                 "evidence_level": update["evidence_level"], "evidence": checked,
                                 "limitations": update.get("limitations", "未提供额外限制说明"),
                                 "time": dt.datetime.now(dt.timezone.utc).isoformat()}
                marker = "\n[EndNote科研管理证据]\n"
                original_note = current["research_notes"].split(marker)[0]
                values["research_notes"] = original_note + marker + json.dumps(evidence_note, ensure_ascii=False, indent=2)
            if update.get("keywords"):
                values["keywords"] = "\r".join(dict.fromkeys(current["keywords"].split("\r") + list(update["keywords"]))).strip("\r")
            if not overwrite:
                values = {col: value for col, value in values.items()
                          if col in {"keywords", "research_notes"} or not current[col].strip() or current[col] == value}
                # Do not add evidence notes when an existing conclusion prevented the write.
                if "custom_1" not in values:
                    values.pop("research_notes", None)
            if not values:
                continue
            for value in values.values():
                sqltext(value)
            styles = add_style(current["text_styles"], values)
            assignments = [f"{col}={sqltext(value)}" for col, value in values.items()] + [f"text_styles={sqltext(styles)}"]
            queries.append("UPDATE refs SET " + ",".join(assignments) + f" WHERE id={rid}")
            queries.append(f"UPDATE refs_ext SET reserved2={int(time.time())} WHERE refs_id={rid}")
            expected[rid] = values
        if queries:
            bridge(p / "data", queries)
        actual = records(p, ids=ids, limit=500)
        for row in actual:
            for col, value in expected.get(int(row["id"]), {}).items():
                if row[col] != value:
                    raise RuntimeError("Enrichment read-back failed.")
        report = {"updated_ids": list(expected), "preserved_ids": [i for i in ids if i not in expected],
                  "records": [{k: r[k] for k in ["id", "title", "translated_title", "custom_1"]} for r in actual]}
        dump(p / "last_enrichment.json", report)
        return report


def acquire_source(session, record_id, pdf_path="", max_chars=45000, source_preference="auto"):
    if not 1000 <= max_chars <= 200000:
        raise ValueError("max_chars must be 1000..200000.")
    p = session_dir(session)
    with locked(p):
        found = records(p, ids=[valid_id(record_id)])
        if not found:
            raise ValueError("Record not found.")
        record = found[0]
        if source_preference not in {"auto", "abstract", "pdf"}:
            raise ValueError("source_preference must be auto, abstract or pdf.")
        if source_preference == "abstract":
            pdf = None
        elif pdf_path:
            pdf = Path(pdf_path).resolve(strict=True)
        else:
            candidates = []
            for link in re.split(r"[\r\n]+", record["link_to_pdf"]):
                if link.startswith("internal-pdf://"):
                    rel = urllib.parse.unquote(link[len("internal-pdf://"):]).replace("\\", "/")
                    candidate = (p / "library.Data/PDF" / rel).resolve()
                    if (p / "library.Data/PDF").resolve() not in candidate.parents:
                        raise ValueError("Unsafe attachment path.")
                    if candidate.is_file():
                        candidates.append(candidate)
            pdf = candidates[0] if candidates else None
        if source_preference == "pdf" and not pdf:
            raise ValueError("No attached PDF found. Supply a verified PDF path or acquire an abstract.")
        kind, source = "abstract", record["url"] or record["electronic_resource_number"]
        text = clean_text(record["abstract"])
        if pdf:
            if pdf.suffix.lower() != ".pdf" or pdf.read_bytes()[:5] != b"%PDF-":
                raise ValueError("Attachment is not a valid PDF file.")
            from pypdf import PdfReader
            reader = PdfReader(str(pdf))
            text = "\n\n".join(f"[PDF page {i+1}]\n{page.extract_text() or ''}" for i, page in enumerate(reader.pages))
            if len(text.strip()) < 100:
                raise ValueError("PDF has too little selectable text; OCR is required before conclusion extraction.")
            # Check full-text identity before enabling conclusions.
            doi = normalize_doi(record["electronic_resource_number"])
            if not doi:
                raise ValueError("Verify the record DOI before using PDF text.")
            if not pdf_identity(text, record["title"], doi):
                raise ValueError("The PDF's front-page title/DOI does not match the record. Verify attachment identity before using it.")
            kind, source = "pdf", str(pdf)
        if not text.strip():
            return {"record_id": record_id, "title": record["title"], "doi": record["electronic_resource_number"],
                    "status": "no_abstract_or_full_text", "conclusions": "NA", "action": "Acquire a verified abstract or PDF; do not infer conclusions from the title."}
        sid = uuid.uuid4().hex
        target = p / "sources" / (sid + ".txt")
        target.parent.mkdir(exist_ok=True)
        target.write_text(text, encoding="utf-8")
        ledger_path = p / "evidence.json"
        ledger = load(ledger_path) if ledger_path.exists() else {}
        ledger[sid] = {"record_id": record_id, "kind": kind, "source": source, "sha256": sha(target), "text_path": str(target)}
        dump(ledger_path, ledger)
        return {"source_id": sid, "record_id": record_id, "title": record["title"], "doi": record["electronic_resource_number"],
                "kind": kind, "source": source, "text": text[:max_chars], "total_chars": len(text), "truncated": len(text) > max_chars,
                "text_path": str(target), "sha256": ledger[sid]["sha256"],
                "identity_verified": bool(record["electronic_resource_number"]),
                "identity_action": "" if record["electronic_resource_number"] else "Identify the DOI from the source and call endnote_repair_metadata before conclusion writes."}


def attach_pdf(session, record_id, pdf_path):
    pdf = Path(pdf_path).resolve(strict=True)
    if pdf.suffix.lower() != ".pdf" or pdf.read_bytes()[:5] != b"%PDF-":
        raise ValueError("A local PDF with %PDF- signature is required.")
    # Identity check is enforced by acquire_source before scholarly extraction.
    with mutation(session, "attach_pdf") as p:
        rows = records(p, ids=[valid_id(record_id)])
        if not rows:
            raise ValueError("Record not found.")
        digest = sha(pdf)
        canonical, seen_hashes, existing_link = [], set(), ""
        pdf_root = (p / "library.Data/PDF").resolve()
        for old_link in re.split(r"[\r\n]+", rows[0]["link_to_pdf"]):
            if not old_link:
                continue
            old_digest = ""
            if old_link.startswith("internal-pdf://"):
                rel = urllib.parse.unquote(old_link[len("internal-pdf://"):]).replace("\\", "/")
                candidate = (pdf_root / rel).resolve()
                if pdf_root not in candidate.parents:
                    raise ValueError("Unsafe existing attachment path.")
                if candidate.is_file():
                    old_digest = sha(candidate)
            if old_digest and old_digest in seen_hashes:
                continue
            canonical.append(old_link)
            if old_digest:
                seen_hashes.add(old_digest)
                if old_digest == digest:
                    existing_link = old_link
        if existing_link:
            links = "\r".join(dict.fromkeys(canonical))
            if links != rows[0]["link_to_pdf"]:
                bridge(p / "data", [f"UPDATE refs SET link_to_pdf={sqltext(links)} WHERE id={record_id}"])
            return {"record_id": record_id, "attachment": existing_link, "sha256": digest, "deduplicated": True}
        rid = str(record_id) + "_" + sha(pdf)[:10]
        dest = p / "library.Data/PDF" / rid / pdf.name
        dest.parent.mkdir(parents=True, exist_ok=True)
        if not dest.exists():
            shutil.copy2(pdf, dest)
        elif sha(dest) != sha(pdf):
            raise ValueError("Attachment destination already exists with different content.")
        link = "internal-pdf://" + rid + "/" + pdf.name
        links = list(dict.fromkeys(canonical + [link]))
        result = "\r".join(x for x in links if x)
        bridge(p / "data", [f"UPDATE refs SET link_to_pdf={sqltext(result)} WHERE id={record_id}"])
        return {"record_id": record_id, "attachment": link, "sha256": sha(dest), "deduplicated": False}


def verify(session):
    p = session_dir(session)
    with locked(p):
        checks = bridge(p / "data", ["CHECK TABLE refs,refs_ext,misc", "SELECT COUNT(*) FROM refs", "SELECT COUNT(*) FROM refs_ext",
                                     "SELECT id FROM refs WHERE id NOT IN (SELECT refs_id FROM refs_ext)"])
        ok_tables = {row[0] for row in checks[0]["rows"] if row[2] == "status" and row[3] == "OK"}
        if ok_tables != {"czy.refs", "czy.refs_ext", "czy.misc"} or any(row[2] == "error" for row in checks[0]["rows"]):
            raise RuntimeError("EndNote table check failed.")
        if checks[3]["rows"]:
            raise RuntimeError("Some records have no refs_ext row.")
        native = groups(p)
        all_ids = {int(row[0]) for row in bridge(p / "data", ["SELECT id FROM refs"])[0]["rows"]}
        if any(not set(g["record_ids"]).issubset(all_ids) for g in native["groups"]):
            raise RuntimeError("A native group references missing records.")
        kind = archive_sync(p)
        database_match = all(sha(f) == sha(p / "library.Data/rdb" / f.name)
                             for f in (p / "data/czy").iterdir() if f.is_file())
        if not database_match:
            raise RuntimeError("Staged database/data directory mismatch.")
        archive_match = None
        if kind == "zip_archive":
            with zipfile.ZipFile(p / "library.enl") as z:
                archive_match = hashlib.sha256(z.read("refs.MYD")).hexdigest() == sha(p / "library.Data/rdb/refs.MYD")
            if not archive_match:
                raise RuntimeError("Archive/data mismatch.")
        report = {"session": session, "record_count": int(checks[1]["rows"][0][0]), "table_checks": checks[0]["rows"],
                  "group_count": len(native["groups"]), "library_format": kind, "database_data_match": database_match, "archive_data_match": archive_match,
                  "stage_library": str(p / "library.enl"), "native_open_verified": False}
        dump(p / "verification.json", report)
        return report


def commit(session):
    report = verify(session)
    p = session_dir(session)
    with locked(p):
        state = load(p / "session.json")
        if state["status"] == "committed":
            return state["commit"]
        if state["status"] != "staged":
            raise ValueError("Session cannot be committed.")
        source = library_path(state["library"])
        with locked(source.parent):
            closed(source)
            if fingerprint(source) != state["fingerprint"]:
                raise RuntimeError("Original library changed since the session began. Begin a fresh session; do not overwrite external changes.")
            backup = STATE / "backups" / (dt.datetime.now().strftime("%Y%m%d_%H%M%S") + "_" + session)
            backup.mkdir(parents=True)
            shutil.copy2(source, backup / source.name)
            shutil.copytree(data_path(source), backup / data_path(source).name)
            if fingerprint(backup / source.name) != state["fingerprint"]:
                raise RuntimeError("Backup verification failed; original was not replaced.")
            marker = source.parent / (source.stem + ".endnote-recovery-" + session + ".json")
            tmp_enl = source.with_name(source.name + ".new-" + session)
            tmp_data = data_path(source).with_name(data_path(source).name + ".new-" + session)
            old_data = data_path(source).with_name(data_path(source).name + ".previous-" + session)
            dump(marker, {"library": str(source), "backup": str(backup), "old_data": str(old_data), "phase": "prepared"})
            shutil.copy2(p / "library.enl", tmp_enl)
            shutil.copytree(p / "library.Data", tmp_data)
            closed(source)
            if fingerprint(source) != state["fingerprint"]:
                raise RuntimeError("Library changed during commit preparation; replacement aborted.")
            try:
                os.replace(data_path(source), old_data)
                os.replace(tmp_data, data_path(source))
                os.replace(tmp_enl, source)
                if fingerprint(source) != fingerprint(p / "library.enl"):
                    raise RuntimeError("Committed library does not match verified stage.")
            except BaseException:
                shutil.copy2(backup / source.name, source)
                # Restore into a fresh directory, so read-only original PDF attachments are safe.
                rescue_data = data_path(source).with_name(data_path(source).name + ".recovered-" + session)
                shutil.copytree(backup / data_path(source).name, rescue_data)
                if data_path(source).exists():
                    os.replace(data_path(source), data_path(source).with_name(data_path(source).name + ".failed-" + session))
                os.replace(rescue_data, data_path(source))
                raise
            result = {"library": str(source), "backup": str(backup), "previous_data": str(old_data),
                      "record_count": report["record_count"], "library_format": report["library_format"],
                      "database_data_match": report["database_data_match"], "archive_data_match": report["archive_data_match"],
                      "recovery_marker": str(marker), "native_open_verified": False}
            dump(marker, {**result, "phase": "committed"})
            state["status"], state["commit"] = "committed", result
            dump(p / "session.json", state)
            return result


def restore_backup(backup_library, target_library):
    backup = library_path(backup_library)
    target = library_path(target_library)
    if (STATE / "backups").resolve() not in backup.parents:
        raise ValueError("Only plugin-created backups can be restored through this tool.")
    closed(target)
    rescue = STATE / "backups" / ("before_restore_" + uuid.uuid4().hex)
    rescue.mkdir(parents=True)
    shutil.copy2(target, rescue / target.name)
    shutil.copytree(data_path(target), rescue / data_path(target).name)
    replacement = data_path(target).with_name(data_path(target).name + ".restore-" + uuid.uuid4().hex)
    shutil.copytree(data_path(backup), replacement)
    preserved = data_path(target).with_name(data_path(target).name + ".before-restore-" + uuid.uuid4().hex)
    with locked(target.parent):
        closed(target)
        os.replace(data_path(target), preserved)
        os.replace(replacement, data_path(target))
        shutil.copy2(backup, target)
    if fingerprint(target) != fingerprint(backup):
        raise RuntimeError(f"Restore verification failed. Recover from {rescue}.")
    return {"restored": str(target), "pre_restore_backup": str(rescue), "verified": True}


def inspect_native(library, scroll_groups_bottom=False):
    import csv
    target = library_path(library)
    ps64 = Path(os.environ.get("WINDIR", r"C:\Windows")) / "System32/WindowsPowerShell/v1.0/powershell.exe"
    result = subprocess.run([str(ps64), "-NoProfile", "-Command",
                             "[Console]::OutputEncoding = New-Object System.Text.UTF8Encoding($false); Get-Process -Name EndNote -ErrorAction Stop | Select-Object Id,MainWindowTitle | ConvertTo-Json -Compress"],
                            capture_output=True, timeout=15, creationflags=0x08000000)
    if result.returncode:
        raise RuntimeError("EndNote is not running. Open the requested library first.")
    processes = json.loads(result.stdout.decode("utf-8-sig", "replace"))
    processes = processes if isinstance(processes, list) else [processes]
    matches = [p for p in processes if f"[{target.name}]" in p["MainWindowTitle"]]
    # X9 can leave the frame caption as "EndNote X9" despite an active MDI library.
    # The native helper independently verifies the active child caption before action.
    if not matches and len(processes) == 1:
        matches = processes
    if len(matches) != 1:
        raise RuntimeError("The requested library is not the active EndNote window. Open or activate it before native inspection.")
    output = STATE / "native" / uuid.uuid4().hex
    output.mkdir(parents=True)
    cmd = [str(ps64), "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(PACKAGE / "server/native_inspect.ps1"),
           "-ProcessId", str(matches[0]["Id"]), "-LibraryName", target.name, "-OutputDirectory", str(output)]
    if scroll_groups_bottom:
        cmd += ["-GroupName", "__scroll_bottom__"]
    result = subprocess.run(cmd, capture_output=True, timeout=55, creationflags=0x08000000)
    if result.returncode or not (output / "native-preview.png").is_file():
        raise RuntimeError("Native EndNote inspection failed: " + result.stderr.decode("utf-8", "replace")[:1500])
    with (output / "native-ui.tsv").open(encoding="utf-8-sig") as stream:
        rows = list(csv.DictReader(stream, delimiter="\t"))
    caption = (output / "native-caption.txt").read_text(encoding="utf-8")
    return {"library": str(target), "window": caption, "native_open_verified": True,
            "reference_text": [r["name"] for r in rows if r["type"] == "ControlType.Text" and r["offscreen"] == "False"][:250],
            "screenshot": str(output / "native-preview.png"), "native_ui_dump": str(output / "native-ui.tsv")}


def close_native(library):
    target = library_path(library)
    try:
        closed(target)
        return {"library": str(target), "library_closed": True, "already_closed": True}
    except RuntimeError:
        pass
    ps64 = Path(os.environ.get("WINDIR", r"C:\Windows")) / "System32/WindowsPowerShell/v1.0/powershell.exe"
    result = subprocess.run([str(ps64), "-NoProfile", "-Command",
                             "[Console]::OutputEncoding = New-Object System.Text.UTF8Encoding($false); Get-Process -Name EndNote -ErrorAction Stop | Select-Object Id,MainWindowTitle | ConvertTo-Json -Compress"],
                            capture_output=True, timeout=15, creationflags=0x08000000)
    if result.returncode:
        raise RuntimeError("Library is unavailable, and no EndNote window can be closed. Check file permissions or another process's lock.")
    processes = json.loads(result.stdout.decode("utf-8-sig", "replace"))
    processes = processes if isinstance(processes, list) else [processes]
    matches = [p for p in processes if f"[{target.name}]" in p["MainWindowTitle"]]
    # X9 can leave the frame caption as "EndNote X9" despite an active MDI library.
    # The native helper independently verifies the active child caption before action.
    if not matches and len(processes) == 1:
        matches = processes
    if len(matches) != 1:
        raise RuntimeError("Activate the requested library in EndNote before normal close. Another document/editor is active.")
    result = subprocess.run([str(ps64), "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(PACKAGE / "server/native_close.ps1"),
                             "-ProcessId", str(matches[0]["Id"]), "-LibraryName", target.name],
                            capture_output=True, timeout=40, creationflags=0x08000000)
    if result.returncode:
        raise RuntimeError("EndNote normal close failed: " + result.stderr.decode("utf-8", "replace")[:1200])
    for _ in range(20):
        try:
            closed(target)
            return {"library": str(target), "library_closed": True, "already_closed": False, "process_terminated": False}
        except RuntimeError:
            time.sleep(0.15)
    raise RuntimeError("EndNote library is still open. Handle any save/confirmation dialog and retry; the process was not terminated.")


