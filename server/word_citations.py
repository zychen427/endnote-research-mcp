"""Strict conversion of Word REF fields to CWYW temporary citations.

This does not manufacture EndNote fields: Word/CWYW must format the copy.
"""
from __future__ import annotations
from copy import deepcopy
from pathlib import Path
import re
import zipfile
from lxml import etree

W = '{http://schemas.openxmlformats.org/wordprocessingml/2006/main}'
DOI = re.compile(r'10\.\d{4,9}/[^\s<>"\]\)]+', re.I)
REF = re.compile(r'^\s*REF\s+(Ref\d+)\b', re.I)


def analyse(path, records):
    path = Path(path).resolve(strict=True)
    if path.suffix.lower() != '.docx':
        raise ValueError('Only .docx is supported.')
    with zipfile.ZipFile(path) as z:
        xml = z.read('word/document.xml')
    root = etree.fromstring(xml)
    lookup = {}
    for record in records:
        doi = str(record.get('electronic_resource_number', '')).strip().lower()
        if doi:
            lookup.setdefault(doi, []).append(record)
    bookmarks = {}
    for p in root.iter(W+'p'):
        names = [x.get(W+'name') for x in p.iter(W+'bookmarkStart')]
        names = [n for n in names if n and re.fullmatch(r'Ref\d+', n, re.I)]
        if not names:
            continue
        text = ''.join(t.text or '' for t in p.iter(W+'t'))
        match = DOI.search(text)
        for name in names:
            if name in bookmarks: raise ValueError('Duplicate bookmark: '+name)
            bookmarks[name] = (match.group(0).rstrip('.,;').lower() if match else None, text)
    mapping, errors = {}, []
    for name, (doi, text) in bookmarks.items():
        candidates = lookup.get(doi, [])
        if not doi or len(candidates) != 1:
            errors.append({'bookmark':name,'doi':doi,'matches':len(candidates)})
            continue
        r = candidates[0]
        author_match = re.search(r'\]\s*([^,;\[]+)', text)
        author = author_match.group(1).strip() if author_match else ''
        year = str(r.get('year','')).strip()
        if not author or not re.fullmatch(r'\d{4}', year):
            errors.append({'bookmark':name,'doi':doi,'error':'missing first author or year'})
            continue
        mapping[name] = {'doi':doi, 'id':int(r['id']), 'author':author, 'year':year}
    fields = []
    for p in root.iter(W+'p'):
        children = list(p)
        i = 0
        while i < len(children):
            c = children[i]
            fc = c.find(W+'fldChar') if c.tag == W+'r' else None
            if fc is None or fc.get(W+'fldCharType') != 'begin':
                i += 1; continue
            start, depth, instr = i, 1, []
            i += 1
            while i < len(children) and depth:
                child = children[i]
                if child.tag == W+'r':
                    inst = child.find(W+'instrText')
                    if inst is not None: instr.append(inst.text or '')
                    f = child.find(W+'fldChar')
                    if f is not None:
                        typ = f.get(W+'fldCharType')
                        if typ == 'begin': depth += 1
                        elif typ == 'end': depth -= 1
                i += 1
            if depth: raise ValueError('Unclosed Word field.')
            match = REF.match(''.join(instr))
            if match:
                name = match.group(1)
                fields.append((p, start, i, name))
                if name not in mapping: errors.append({'field':name,'error':'unmatched bookmark or DOI'})
    return root, mapping, fields, errors


def preflight(path, records):
    _, mapping, fields, errors = analyse(path, records)
    return {'document':str(Path(path).resolve()), 'references_matched':len(mapping),
            'ref_fields':len(fields), 'used_bookmarks':len({f[3] for f in fields}),
            'errors':errors, 'mapping':mapping,
            'status':'ready_for_temporary_citations' if fields and not errors else 'blocked'}


def convert(path, output, records):
    source, dest = Path(path).resolve(strict=True), Path(output).resolve()
    if source == dest or dest.exists():
        raise ValueError('Output must be a new file, distinct from the source.')
    root, mapping, fields, errors = analyse(source, records)
    if errors or not fields:
        raise ValueError('Preflight failed; resolve all unmatched fields before conversion: '+str(errors))
    # Work backwards so earlier XML positions remain stable.
    for p, start, end, name in reversed(fields):
        children = list(p)
        first = children[start]
        run = etree.Element(W+'r')
        props = first.find(W+'rPr')
        if props is not None:
            props = deepcopy(props)
            # Temporary citation delimiters should stay readable before CWYW formats them.
            for e in props.findall(W+'vertAlign'): props.remove(e)
            run.append(props)
        t = etree.SubElement(run, W+'t')
        item = mapping[name]
        t.text = '{%s, %s #%d}' % (item['author'], item['year'], item['id'])
        for c in children[start:end]: p.remove(c)
        p.insert(start, run)
    # Consecutive superscript REF fields separated by a comma represent one
    # citation cluster. Keep the grouping for CWYW's numbering and sorting.
    groups = len(fields)
    touched = {id(p): p for p, _, _, _ in fields}
    for p in touched.values():
        i = 0
        while i + 2 < len(p):
            a, sep, b = p[i:i+3]
            def sole_text(node):
                if node.tag != W+'r': return None
                payload = [x for x in node if x.tag != W+'rPr']
                return payload[0] if len(payload) == 1 and payload[0].tag == W+'t' else None
            x, y, z = sole_text(a), sole_text(sep), sole_text(b)
            if (x is not None and y is not None and z is not None and
                (x.text or '').startswith('{') and (x.text or '').endswith('}') and
                (y.text or '').strip() == ',' and (z.text or '').startswith('{') and (z.text or '').endswith('}')):
                x.text = x.text[:-1] + '; ' + z.text[1:]
                p.remove(sep); p.remove(b); groups -= 1
            else:
                i += 1
    dest.parent.mkdir(parents=True, exist_ok=True)
    created = False
    try:
        with dest.open('xb') as file:
            created = True
            with zipfile.ZipFile(source) as zin, zipfile.ZipFile(file, 'w') as zout:
                for item in zin.infolist():
                    data = etree.tostring(root, encoding='UTF-8', xml_declaration=True, standalone=True) if item.filename == 'word/document.xml' else zin.read(item.filename)
                    zout.writestr(item, data)
    except Exception:
        if created: dest.unlink(missing_ok=True)
        raise
    return {'output':str(dest), 'temporary_citation_references':len(fields), 'citation_groups':groups,
            'references_matched':len(mapping), 'native_endnote_fields_created':False,
            'next_step':'Open this copy with the matching EndNote library and use CWYW Update Citations and Bibliography. The existing bibliography remains and must be handled after verification.'}
