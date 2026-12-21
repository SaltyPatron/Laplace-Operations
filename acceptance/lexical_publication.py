"""Compare publisher relations to desktop claim IDs, witness multiplicities and live standings."""
import argparse
from collections import Counter, defaultdict
import csv
import hashlib
import json
from pathlib import Path
import re
from xml.etree import ElementTree as ET

from installed_parity import desktop
from role_evidence import turn_context
from ud_publication import sql_json


def one(root, pattern):
    paths = [p for p in root.glob(pattern) if p.is_file()]
    if len(paths) != 1:
        raise ValueError(f"Expected one input for {pattern}, found {paths}")
    return paths[0]


def declared_errata(recipe):
    edits = {}
    for line in recipe.splitlines():
        if line.startswith('erratum '):
            _, name, digest, change = line.split(maxsplit=3)
            if name in edits or not re.fullmatch('[0-9a-f]{32}', digest):
                raise ValueError(f'Invalid erratum for {name}')
            edits[name] = change.split('|')
    return edits


def publisher_xml(path, edits, corrected):
    """Independently parse the publisher bytes. Keep each original parser diagnostic."""
    if path.name not in edits:
        return ET.parse(path)
    raw = path.read_bytes()
    try:
        ET.fromstring(raw)
    except ET.ParseError as exc:
        diagnostic = str(exc)
    else:
        raise ValueError(f'Publisher input now parses without an erratum for {path.name}')
    before, after = (item.encode('utf-8') for item in edits[path.name])
    if not before or not after or raw.count(before) != 1:
        raise ValueError(f'Erratum is not unique in {path.name}')
    parsed = ET.fromstring(raw.replace(before, after, 1))
    corrected[path.name] = dict(sha256=hashlib.sha256(raw).hexdigest(), diagnostic=diagnostic,
                                rolesets=len(parsed.findall('.//roleset')),
                                roles=len(parsed.findall('.//role')), examples=len(parsed.findall('.//example')))
    return parsed


def xml_rows(root, source, rejected, recipe='', corrected=None):
    if corrected is None:
        corrected = {}
    if source == 'propbank':
        edits = declared_errata(recipe)
        files = sorted(root.glob('PropBank/propbank-*/frames/*.xml'))
        for path in files:
            try:
                tree = publisher_xml(path, edits, corrected)
            except ET.ParseError as error:
                rejected[str(path.relative_to(root))] = str(error)
                continue
            for predicate in tree.iter('predicate'):
                for roleset in predicate.findall('roleset'):
                    key = roleset.attrib['id']
                    yield 'sense', (predicate.attrib['lemma'], 'sense', key)
                    if roleset.get('name'):
                        yield 'definition', (key, 'definition', roleset.attrib['name'])
                    for example in roleset.findall('example'):
                        text = example.findtext('text')
                        if not text:
                            rejected[f'{path.name}/{key}'] = 'missing example text'
                            continue
                        yield 'example', (key, 'usage example', text)
                        if example.get('src'):
                            yield 'attribution', (text, 'example source', example.attrib['src'])
                        for rel in example.findall('propbank/rel'):
                            if rel.text:
                                yield 'predicate', (text, 'predicate', rel.text)
                        for arg in example.findall('propbank/arg'):
                            if not arg.text:
                                continue
                            label = arg.attrib['type']
                            numbered = re.fullmatch(r'[RC-]*ARG([0-9]+)', label)
                            role = (key, numbered[1]) if numbered else label
                            yield 'argument', (text, role, arg.text)
                    for role in roleset.findall('roles/role'):
                        slot = key, role.attrib['n']
                        yield 'slot', (key, 'argument slot', slot)
                        yield 'number', (slot, 'number', role.attrib['n'])
                        if role.get('descr'):
                            yield 'description', (slot, 'description', role.attrib['descr'])
        for name in edits.keys() - corrected.keys():
            rejected.setdefault(name, 'declared input correction not verified')
        return
    directory = 'vn-gl' if source == 'verbnet-gl' else 'verbnet3.4'
    for path in sorted(root.glob(f'VerbNet/verbnet-*/{directory}/*.xml')):
        for cl in ET.parse(path).iter():
            if cl.tag not in ('VNCLASS', 'VNSUBCLASS'):
                continue
            key = cl.attrib['ID']
            for member in cl.findall('MEMBERS/MEMBER'):
                yield 'member', (key, 'verb member', member.attrib['name'])
            for sub in cl.findall('SUBCLASSES/VNSUBCLASS'):
                yield 'subclass', (key, 'subclass', sub.attrib['ID'])
            for role in cl.findall('THEMROLES/THEMROLE'):
                yield 'role', (key, role.attrib['type'])
            for desc in cl.findall('FRAMES/FRAME/DESCRIPTION'):
                if desc.get('primary'):
                    yield 'frame', (key, 'syntactic frame', desc.attrib['primary'])


def lmf_rows(path, codes):
    keys = {}
    languages = []
    for _, node in ET.iterparse(path):
        if node.tag == 'Lexicon':
            languages.append(node.attrib['language'])
        if node.tag == 'Synset':
            ili = node.get('ili')
            keys[node.attrib['id']] = ili if ili and ili != 'in' else node.attrib['id']
        if node.tag in ('Synset', 'LexicalEntry'):
            node.clear()
    if len(languages) != 1:
        raise ValueError(f'Expected one Lexicon in {path}, found {len(languages)}')
    language = codes.get(languages[0], languages[0])
    for _, node in ET.iterparse(path):
        if node.tag == 'Synset':
            key = keys[node.attrib['id']]
            for rel in node.findall('SynsetRelation'):
                yield 'relation', (key, rel.attrib['relType'], keys[rel.attrib['target']])
            for tag in ('Definition', 'Example', 'ILIDefinition'):
                for item in node.findall(tag):
                    if item.text:
                        yield tag, (key, 'example' if tag == 'Example' else 'definition', item.text)
            node.clear()
        elif node.tag == 'LexicalEntry':
            word = node.find('Lemma').attrib['writtenForm']
            for sense in node.findall('Sense'):
                yield 'sense', (word, 'lexical sense', (word, language, keys[sense.attrib['synset']]))
            node.clear()


def wn_rows(root, source, rejected):
    if source in ('open-english-wordnet', 'open-multilingual-wordnet'):
        paths = ([one(root, 'OpenEnglishWordNet-*/**/english-wordnet-*.xml')]
                 if source == 'open-english-wordnet'
                 else sorted(root.glob('OMW-*/omw-*/**/omw-*.xml')))
        if not paths:
            raise ValueError(f'No WN-LMF inputs for {source}')
        # Only aliases explicitly listed by the ISO publisher share a language key.
        # Preserve arbitrary tags and every codepoint of each written form.
        codes = {alias: row[0] for row in tsv(root/'ISO639/iso-639-3.tab')
                 if row and row[0] != 'Id' for alias in row[:4] if alias}
        for path in paths:
            yield from lmf_rows(path, codes)
        return
    index = {key: ili for ili, key in tsv(root / 'CILI/ili-map-pwn30.tab')}
    vocab = {}
    for pos in ('noun', 'verb', 'adj', 'adv'):
        name = 'wordnet-pointer-adverb' if pos == 'adv' else 'wordnet-pointer'
        path = Path(__file__).resolve().parents[2] / 'Laplace-Engine/recipes/vocabularies' / (name + '.tsv')
        vocab[pos] = {key: value.strip('"') for key, value in
                      re.findall(r'^"([^"]+)"\s+(.+)$', path.read_text(encoding='utf-8'), re.M)}
    words = {}
    pointers = []
    for pos in ('noun', 'verb', 'adj', 'adv'):
        path = root / 'Wordnet/WordNet-3.0/dict' / ('data.' + pos)
        for line in path.read_text(encoding='utf-8').splitlines():
            if not line or line.startswith(' '):
                continue
            data, gloss = line.split('|', 1)
            fields = data.split()
            ili = index[fields[0] + '-' + fields[2]]
            yield 'gloss', (ili, 'definition', gloss.strip())
            end = 4 + 2 * int(fields[3], 16)
            words[ili] = [(word.replace('_', ' '), 'eng', ili) for word in fields[4:end:2]]
            for i in range(end + 1, end + 1 + 4 * int(fields[end]), 4):
                symbol, dest, kind, slots = fields[i:i+4]
                other = index.get(dest + '-' + kind) or index[dest + '-s']
                pointers.append((ili, vocab[pos][symbol], other, slots))
    for ili, relation, other, slots in pointers:
        if slots == '0000':
            yield 'concept pointer', (ili, relation, other)
        else:
            source_slot, target_slot = int(slots[:2], 16), int(slots[2:], 16)
            if not source_slot or not target_slot:
                raise ValueError((ili, relation, other, slots))
            yield 'sense pointer', (words[ili][source_slot-1], relation, words[other][target_slot-1])


def tsv(path):
    with path.open(encoding='utf-8-sig') as stream:
        yield from csv.reader(stream, delimiter='\t', quoting=csv.QUOTE_NONE)


def slot_values(name):
    path = Path(__file__).resolve().parents[2] / 'Laplace-Native/manifest/slots' / (name + '.tsv')
    return {r[0]: r[3] for r in tsv(path) if len(r) >= 4 and r[2] == 'live'}


def corpus_rows(root, source, rejected):
    if source == 'brown':
        upos, tags = slot_values('upos'), slot_values('brown')
        table = Path(__file__).resolve().parents[2] / 'Laplace-Native/manifest/slots/edges-tagsets.tsv'
        mapping = {tags[r[1]]: upos[r[3]] for r in tsv(table) if r and r[0] == 'brown' and r[2] == 'upos'}
        for path in sorted((root / 'Brown/brown').glob('c[a-z][0-9][0-9]')):
            for token in path.read_text(encoding='utf-8').split():
                word, _, tag = token.rpartition('/')
                if not word or tag not in mapping:
                    rejected[tag] = rejected.get(tag, 0) + 1
                else:
                    yield 'tag', (word, mapping[tag])
    elif source == 'semlink':
        vn = {}
        for path in sorted(root.glob('VerbNet/verbnet-*/verbnet3.4/*.xml')):
            for node in ET.parse(path).iter():
                if node.tag in ('VNCLASS', 'VNSUBCLASS'):
                    name = node.attrib['ID']
                    vn[re.search(r'-(\d.*)$', name).group(1)] = name
        base = one(root, 'SemLink/semlink-*/instances/pb-vn2.json')
        for key, classes in json.loads(base.read_text(encoding='utf-8')).items():
            for number, roles in classes.items():
                cls = vn.get(number, number)
                yield 'class', (key, cls)
                for arg, value in roles.items():
                    yield 'binding', ((key, cls), arg, value)
        for label, frames in json.loads(base.with_name('vn-fn2.json').read_text(encoding='utf-8')).items():
            number = re.sub(r'-[^0-9-][^-]*$', '', label)
            for frame in frames:
                yield 'frame', (vn.get(number, number), frame)
    elif source == 'wordframenet':
        for file in ('WFN/WordFrameNet', 'XWFN/eXtendedWFN'):
            path = root / 'WordFrameNet' / file
            for line in path.read_text(encoding='utf-8').splitlines():
                if line.startswith('Frame:'):
                    frame = line.split()[1]
                elif line.strip():
                    match = re.fullmatch(r'(.+?)([ |])([nvasr])\s+(\d{8})-([nvasr])(?:\s+(.*))?', line)
                    lemma, sep, pos, offset, category, desc = match.groups()
                    ref = ('WordNet', '1.6', offset, category)
                    values = [frame, (lemma.replace('_', ' '), 'eng', ref), pos]
                    if sep == '|':
                        annotation, _, desc = desc.partition(' ')
                        values.append(annotation)
                    if desc:
                        values.append(desc)
                    yield file, tuple(values)
    elif source == 'roget-thesaurus':
        path = root / 'ProjectGutenberg/text/rogets-thesaurus-of-english-words-and-phrases.txt'
        text = path.read_text(encoding='utf-8-sig')
        for title, first in re.findall(r'^\d+[a-z]?\.[ \t]*(.+?)[ \t]*—\s*N\.\s*([^,;\n]+)', text, re.M):
            word = re.split(r'[\[&†]', first, 1)[0].strip().rstrip('.')
            if word:
                yield 'opening noun', (title.strip(), 'related word', word)
    else:
        raise ValueError(source)


def mapping_rows(root, source, rejected):
    if source == 'mapnet':
        for frame, synset in tsv(root / 'MapNet-0.1/mapping_frame_synsets.txt'):
            yield 'frame', (frame, synset)
        for frame, lu, synset in tsv(root / 'MapNet-0.1/mapping_lus_synsets.txt'):
            yield 'lexical unit', ((frame, lu), synset)
            yield 'membership', ((frame, lu), frame)
    elif source == 'verbatlas':
        records = tsv(one(root, 'VerbAtlas-1.1/VerbAtlas-1.1.0/**/VA_frame_info.tsv'))
        next(records)
        for key, name, definition, _, _, brief in records:
            yield 'name', (key, 'name', name)
            yield 'definition', (key, 'definition', definition)
            if brief:
                yield 'short', (key, 'short definition', brief)
    elif source == 'predicate-matrix':
        records = tsv(one(root, 'PredicateMatrix.v1.3/PredicateMatrix.v*.txt'))
        next(records)
        for line, fields in enumerate(records, 2):
            if not fields:
                continue
            pred, role = (s.partition(':')[2] for s in fields[2:4])
            if not pred or pred == 'NULL':
                rejected[f'line {line}'] = 'missing predicate'
                continue
            subject = (pred, fields[0].partition(':')[2] if role == 'NULL' else role)
            for idx, name in [(8, 'lemma'), (9, 'thematic role'), (16, 'argument'), (18, 'domain'), (19, 'sumo')]:
                value = fields[idx].partition(':')[2]
                if value and value != 'NULL':
                    yield name, (subject, name, value)
    elif source == 'cili':
        for line in (root / 'CILI/ili.ttl').read_text(encoding='utf-8').splitlines():
            match = re.fullmatch(r'<(i\d+)>\s+a\s+<(\w+)>\s*;.*', line)
            if match:
                key, label = match.groups()
                yield 'type', (key, 'a', label)
            elif line.lstrip().startswith('skos:definition'):
                literal = line.split('"', 1)[1]
                text, _, rest = literal.rpartition('"')
                obj = json.loads('"' + text + '"')
                yield 'definition', (key, 'skos:definition', (obj, 'eng') if rest.startswith('@en') else obj)
    else:
        raise ValueError(source)


def expression(shape, data='v'):
    if isinstance(shape, str):
        return f"laplace_text_id(({data})#>>'{{}}')"
    return 'laplace_compose(ARRAY[' + ','.join(expression(x, f'({data})->{i}') for i, x in enumerate(shape)) + '])'


def compare(rows, wid, query):
    if not re.fullmatch('[0-9a-f]{32}', wid):
        raise ValueError(wid)
    groups = defaultdict(Counter)
    for field, row in rows:
        groups[field, expression(row)][row] += 1
    if not groups:
        raise ValueError('No publisher records')
    report = {}
    for (field, expr), counter in groups.items():
        result = report.setdefault(field, dict(raw=0, distinct=0, missing=0, undercount=0, unrated=0, examples=[]))
        values = list(counter.items())
        for pos in range(0, len(values), 16000):
            block = values[pos:pos + 16000]
            sql = f"""
                WITH input AS (SELECT data->0 v, (data->>1)::bigint n FROM
                    jsonb_array_elements({sql_json(block)}) data),
                expected AS MATERIALIZED (SELECT v,n,{expr} id FROM input),
                audited AS MATERIALIZED (
                    SELECT e.*, a.tokens, c.matches FROM expected e
                    LEFT JOIN public.attestation a ON a.witness='{wid}' AND a.claim=e.id AND a.games>0
                    LEFT JOIN public.consensus c ON c.claim=e.id)
                SELECT json_build_array(count(*) FILTER (WHERE tokens IS NULL),
                        count(*) FILTER (WHERE tokens<n), count(*) FILTER (WHERE tokens>0 AND coalesce(matches,0)=0),
                        (SELECT json_agg(problem) FROM (SELECT v,n,tokens,matches FROM audited
                         WHERE tokens IS NULL OR tokens<n OR coalesce(matches,0)=0 LIMIT 3) problem))
                FROM audited"""
            try:
                subset = query(sql)
            except Exception as error:
                error.add_note(f'{field} records {pos+1} through {pos+len(block)} for {wid}')
                raise
            result['raw'] += sum(n for _, n in block)
            result['distinct'] += len(block)
            for key, count in zip(('missing', 'undercount', 'unrated'), subset[:3]):
                result[key] += count
            result['examples'] += (subset[3] or [])[:3-len(result['examples'])]
    return report


def audit(root, source, share, query, witness=None):
    recipe = (share/'recipes'/source/'source').read_text(encoding='utf-8')
    name, = re.findall(r'^witness (.+)$', recipe, re.M)
    if witness and not re.fullmatch('[0-9a-f]{32}', witness):
        raise ValueError('Invalid witness')
    selected = f" AND witness='{witness}'::blake3" if witness else ''
    wid, = query(f"""SELECT json_agg(witness) FROM laplace_witnesses_named()
                       WHERE name=({sql_json([name])})->>0{selected}""") or []
    parser = (xml_rows if source in ('verbnet', 'verbnet-gl', 'propbank') else
              wn_rows if source in ('open-english-wordnet', 'open-multilingual-wordnet', 'princeton-wordnet') else
              corpus_rows if source in ('semlink', 'brown', 'wordframenet', 'roget-thesaurus') else mapping_rows)
    rejected = {}
    corrected = {}
    rows = (xml_rows(root, source, rejected, recipe, corrected) if parser is xml_rows
            else parser(root, source, rejected))
    fields = compare(rows, wid, query)
    return dict(source=source, witness=wid, fields=fields, rejected=rejected, corrected=corrected)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('root', type=Path)
    parser.add_argument('sources', nargs='+')
    parser.add_argument('--witness', help='Check one exact reading of a named source')
    args = parser.parse_args()
    if args.witness and len(args.sources) != 1:
        parser.error('Provide one source with --witness')
    config = desktop()
    _, share, _, _, query = turn_context(config)
    failures = 0
    for source in args.sources:
        result = audit(args.root, source, share, query, args.witness)
        print(json.dumps(dict(host=config['host'], db=config['db'], **result)), flush=True)
        failures += bool(result['rejected']) or any(v[k] for v in result['fields'].values()
                                                  for k in ('missing', 'undercount', 'unrated'))
    raise SystemExit(int(bool(failures)))
