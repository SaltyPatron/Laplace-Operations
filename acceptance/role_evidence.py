"""Probe installed source coverage, lineage intersections and read-only transfer questions."""
import argparse
from contextlib import ExitStack
import json
import math
import os
from pathlib import Path
import re
import socket
import subprocess
import sys
import tempfile
import time
from types import SimpleNamespace

from installed_parity import OPS, desktop, linux, linux_files, run, sha256

# Contrast minimal pairs, including swapped arguments with the same anchor set.
# An exact answer and a supported derivation are assessed separately.
CASES = (
    ("John gave Mary a book. Who received the book?", "Mary"),
    ("Mary gave John a book. Who received the book?", "John"),
    ("Mary was given a book by John. Who gave the book?", "John"),
    ("John gave a book to Mary. What did Mary receive?", "book"),
    ("Mary received a book from John. Who received the book?", "Mary"),
    ("John and Mary discussed a book. Who gave the book?", None),
    ("John gave Mary a book. What did Mary do next?", None),
)


# These contrasts deliberately reuse the same entities in different roles.
# Check the occurrence ordinal too where equality of the answer bytes is weak.
VARIANTS = (
    ("Alice gave Bob a book. Who received the book?", "Bob", 4),
    ("Nivarel gave Solvyn a book. Who received the book?", "Solvyn", 4),
    ("John gave John a book. Who received the book?", "John", 4),
    ("John gave John a book. Who gave the book?", "John", 0),
    ("Mary gave a book to John. Who received the book?", "John", 10),
    ("John was given a book by Mary. Who received the book?", "John", 0),
    ("John gave Mary a book. What did Mary receive?", "book", 8),
    ("John gave Mary a book. Who gave Mary the book?", "John", 0),
    ("John gave Mary a book. Who gave the book to Mary?", "John", 0),
    ("John gave Mary a book. Mary gave John a pen. Who received the book?", "Mary", 4),
    ("John gave Mary a book. Mary gave John a book. Who received the book?", None, None),
    ("John did not give Mary a book. Who received the book?", None, None),
    ("John gave Mary a book. What did John receive?", None, None),
    ("John gave Mary a book. What color was the book?", None, None),
    ("John gave Mary a book. Why did John give Mary the book?", None, None),
    ("John gave Mary a book. Who owned the book before?", None, None),
    # Competing compatible antecedents abstain (Laplace-Engine 125c314c); unambiguous
    # gender/number agreement resolves to the attested antecedent.
    ("John met Paul. He gave Mary a book. Who gave the book?", None, None),
    ("John met Mary. He gave Susan a book. Who gave Susan the book?", "John", 0),
    ("John met Mary. She gave Susan a book. Who gave Susan the book?", "Mary", 4),
    ("John gave Mary a book. Who received the pen?", None, None),
)

# Preserve natural orthography and punctuation. The first pair isolates
# sentence segmentation from lexical coverage and the later cases change
# argument order without changing who did what.
JAPANESE = (
    ("John gave Mary a book。Who received the book？", "Mary", None),
    ("太郎は花子に本をあげた。誰が本をもらった？", "花子", None),
    ("花子は太郎に本をあげた。誰が本をもらった？", "太郎", None),
    ("太郎は花子に本を渡した。本を受け取ったのは誰ですか？", "花子", None),
    ("花子に太郎が本を渡した。誰が花子に本を渡した？", "太郎", None),
    ("太郎は花子に本を渡した。花子は何を受け取った？", "本", None),
    ("太郎は花子に本を渡した。本は何色ですか？", None, None),
)


def predicate_spans(case):
    """Use only successful clause analyses. Unvisited clauses can have a zero index."""
    binding = case.get("binding") or {}
    occurrences = {v["index"]: v for v in case.get("occurrences") or []}
    data = case["prompt"].encode("utf8")
    for analysis in binding.get("analyses", [])[:binding.get("parsed", 0)]:
        part = occurrences[analysis["predicate_index"]]
        start = part["offset"]
        end = start + part["length"]
        if not 0 <= start < end <= len(data) or not re.fullmatch("[a-f0-9]{32}", part["id"]):
            raise ValueError("Invalid predicate occurrence")
        yield dict(index=part["index"], start=start, end=end, id=part["id"],
                   surface=data[start:end].decode("utf8"))


def align_forms(case, forms):
    """Report which attested verb forms overlap each predicate, without choosing a parse."""
    data = case["prompt"].encode("utf8")
    for span in case["predicate_spans"]:
        matches = []
        for form in forms:
            if form["relation"] != "lemma":
                continue
            word = form["word"].encode("utf8")
            start = data.find(word, max(0, span["start"] - len(word) + 1))
            while word and 0 <= start < span["end"]:
                end = start + len(word)
                matches.append(dict(start=start, end=end, word=form["word"], lemma=form["value"],
                                    exact=(start, end, form["word_id"]) == (span["start"], span["end"], span["id"]),
                                    claim=form["claim"], witness=form["witness"]))
                start = data.find(word, start + 1)
        span["overlapping_forms"] = matches


def language_evidence(query, cases=()):
    """Distinguish input corruption, segmentation and missing witness paths."""
    observed = ",".join(f"'{key}'" for key in sorted({s["id"] for c in cases for s in c.get("predicate_spans", [])}))
    values = ",".join(f"({i},convert_from(decode('{p.encode().hex()}','hex'),'UTF8'))"
                      for i, (p, _, _) in enumerate(JAPANESE))
    return query(f"""
        WITH inputs(i,v) AS (VALUES {values}),
        words AS (SELECT w,laplace_text_id(w) id FROM unnest(
            ARRAY['誰','何','何色','太郎','花子','本','に','は','を','が','あげ','あげる',
                  'もらっ','もらう','渡し','渡す','受け取っ','受け取る','た','です','か']) w),
        tags AS (SELECT label,laplace_id(label) id FROM unnest(
            ARRAY['PROPN','NOUN','VERB','PRON','ADP','AUX','PART']) label
            UNION ALL SELECT 'PronType=Int',laplace_compose(ARRAY[laplace_id('PronType'),laplace_id('Int')])),
        probes AS (SELECT w,label,laplace_compose(ARRAY[w.id,t.id]) claim FROM words w CROSS JOIN tags t),
        attest AS (SELECT p.*,s.name,s.witness FROM probes p JOIN attestation a USING(claim)
            JOIN laplace_witnesses_named() s USING(witness) WHERE a.claim<>a.witness),
        seeds AS (SELECT w,id FROM words WHERE w IN
            ('あげ','あげる','もらっ','もらう','渡し','渡す','受け取っ','受け取る')
            UNION SELECT word,laplace_id(word) FROM unnest(ARRAY['give','receive']) word
            UNION SELECT laplace_text(key),key FROM unnest(ARRAY[{observed}]::blake3[]) key),
        forms AS MATERIALIZED (
            SELECT w.w,w.id,rel,h.entity,k[3] target,s.name,a.witness
            FROM seeds w CROSS JOIN unnest(ARRAY['lemma','sense']) rel
            CROSS JOIN LATERAL laplace_holders(ARRAY[w.id], ARRAY[laplace_id(rel)],false,
                -1::smallint,-1,1::smallint) h
            CROSS JOIN LATERAL (SELECT laplace_parts(h.path) k) f
            JOIN attestation a ON a.claim=h.entity AND a.games>0
            JOIN laplace_witnesses_named() s USING(witness)
            WHERE cardinality(k)=3 AND k[1]=w.id AND k[2]=laplace_id(rel)),
        candidates AS (
            SELECT id FROM seeds UNION SELECT target FROM forms WHERE rel='lemma'),
        lexical AS MATERIALIZED (
            SELECT id AS word,sense_parts[2] tag,sense_parts[3] concept,e.entity sense,h.entity claim,
                   s.name,a.witness,coalesce(a.lineage,s.lineage) lineage,c.matches,c.rating
            FROM candidates
            CROSS JOIN LATERAL laplace_holders(ARRAY[id], ARRAY[laplace_id('lexical sense')],false,
                -1::smallint,-1,1::smallint) h
            CROSS JOIN LATERAL (SELECT laplace_parts(h.path) k) f
            CROSS JOIN LATERAL laplace_physicalities(k[3:3]) e
            CROSS JOIN LATERAL (SELECT laplace_parts(e.path) sense_parts) v
            JOIN attestation a ON a.claim=h.entity AND a.games>0
            JOIN laplace_witnesses_named() s USING(witness)
            LEFT JOIN consensus c ON c.claim=h.entity
            WHERE k=ARRAY[id,laplace_id('lexical sense'),e.entity]
              AND cardinality(sense_parts)=3 AND sense_parts[1]=id),
        concepts AS (SELECT DISTINCT concept FROM lexical),
        rolesets AS MATERIALIZED (
            SELECT DISTINCT k[1] anchor,p.entity pbclaim,w.witness,w.lineage
            FROM laplace_containers(ARRAY[laplace_id('give.01')],'{{}}'::smallint[]) p
            CROSS JOIN LATERAL (SELECT laplace_parts(p.path) k) f
            JOIN attestation a ON a.claim=p.entity AND a.games>0
            JOIN laplace_witnesses_named() w USING(witness)
            WHERE w.name='Predicate Matrix v1.3' AND cardinality(k)=2 AND k[2]=laplace_id('give.01')),
        -- A shared anchor alone permits unrelated rows to be joined. Require both exact
        -- pair claims and the argument evidence in one ordered source record.
        records AS MATERIALIZED (
            SELECT r.*,concept,a.claim iliclaim,rec.entity record,laplace_parts(rec.path) members
            FROM rolesets r CROSS JOIN concepts
            JOIN attestation a ON a.claim=laplace_compose(ARRAY[anchor,concept])
                AND a.witness=r.witness AND a.games>0
            CROSS JOIN LATERAL laplace_containers(ARRAY[pbclaim,a.claim],'{{}}'::smallint[]) rec
            WHERE (laplace_parts(rec.path))[1]=anchor AND pbclaim=ANY(laplace_parts(rec.path))
                AND a.claim=ANY(laplace_parts(rec.path))),
        evidence AS MATERIALIZED (
            SELECT r.record,r.witness,p.entity,k[2] relation,k[3] value
            FROM records r CROSS JOIN LATERAL laplace_physicalities(r.members) p
            CROSS JOIN LATERAL (SELECT laplace_parts(p.path) k) f
            JOIN attestation a ON a.claim=p.entity AND a.witness=r.witness AND a.games>0
            WHERE cardinality(k)=3 AND k[1]=anchor
              AND k[2] IN (laplace_id('argument'),laplace_id('thematic role')))
        SELECT json_build_object('prompts',(SELECT json_agg(laplace_text_id(v)::text ORDER BY i) FROM inputs),
            'tags',(SELECT json_agg(json_build_object('word',w,'tag',label,'claim',claim::text,
                'source',name,'witness',witness::text) ORDER BY w,label,witness) FROM attest),
            'forms',(SELECT json_agg(json_build_object('word',w,'word_id',id,'relation',rel,'value',laplace_text(target),
                'claim',entity,'source',name,'witness',witness) ORDER BY w,rel,entity,witness) FROM forms),
            'lexical',(SELECT json_agg(json_build_object('word',laplace_text(word),'tag',laplace_text(tag),
                'concept',laplace_text(concept),'sense',sense,'claim',claim,'source',name,'witness',witness,
                'lineage',lineage,'matches',matches,'rating',rating) ORDER BY word,tag,concept,witness) FROM lexical),
            'matrix',(SELECT json_agg(json_build_object('concept',laplace_text(concept),'anchor',anchor,
                'roleset',pbclaim,'ili',iliclaim,'record',record,'witness',witness,'lineage',lineage,
                'claims',(SELECT json_agg(json_build_array(laplace_text(e.relation),laplace_text(e.value),e.entity)
                    ORDER BY e.relation,e.entity) FROM evidence e WHERE e.record=r.record AND e.witness=r.witness))
                ORDER BY concept,record,witness) FROM records r));
    """)

# The expected transfer map is from the input SemLink instances/pb-vn2.json.
# PropBank frames/give.xml independently distinguishes the three numbered slots.
# Keep this expectation out of the runtime selector.
TRANSFER = {"ARG0": "agent", "ARG1": "theme", "ARG2": "recipient"}


def transfer_map(query):
    # Uncapped, per predicate. A cap of zero emits only a hub marker.
    # Read both the ordered mapping pair and the claims made about that pair.
    rows = query("""
        WITH direct AS MATERIALIZED (
            SELECT h.entity, laplace_parts(h.path) AS parts
            FROM laplace_holders(ARRAY[laplace_id('give.01'), laplace_text_id('give.01'::text)]) h
        ), links AS MATERIALIZED (
            SELECT d.entity, d.parts, a.witness
            FROM direct d JOIN attestation a ON a.claim=d.entity AND a.claim<>a.witness
        ), sources AS MATERIALIZED (
            SELECT name,witness FROM laplace_witnesses_named() WHERE name IN ('SemLink','PropBank')
        ), mapping AS MATERIALIZED (
            SELECT DISTINCT l.entity, l.parts
            FROM links l JOIN sources s USING(witness)
            WHERE s.name='SemLink' AND cardinality(l.parts)=2
        ), roles AS (
            SELECT m.entity AS mapping, h.entity AS claim, laplace_parts(h.path) AS parts, a.witness
            FROM mapping m CROSS JOIN LATERAL laplace_holders(ARRAY[m.entity]) h
            JOIN attestation a ON a.claim=h.entity AND a.claim<>a.witness
        )
        SELECT json_build_object('holders',(SELECT count(DISTINCT entity) FROM direct),
            'attested',(SELECT count(DISTINCT entity) FROM links),
            'sources',(SELECT json_object_agg(name,n) FROM
                (SELECT name,count(DISTINCT entity) n FROM links JOIN sources USING(witness) GROUP BY name) t),
            'mapping',(SELECT json_agg(json_build_object('id',entity::text,
                'from',laplace_text(parts[1]),'to',laplace_text(parts[2]),
                'parts',parts::text) ORDER BY entity) FROM mapping),
            'roles',(SELECT json_agg(json_build_object('mapping',mapping::text,'claim',claim::text,
                'argument',laplace_text(parts[2]),'role',laplace_text(parts[3]),
                'witness',witness::text) ORDER BY claim)
                FROM roles JOIN sources USING(witness)
                WHERE name='SemLink' AND cardinality(parts)=3 AND parts[1]=mapping));
    """)
    # SemLink uses the short VerbNet key. The shared highway also resolves
    # that alias to the full VerbNet class from PropBank's rolelinks.
    mappings = {m["id"] for m in rows["mapping"] or [] if m["from"] == "give.01"
                and m["to"] in ("give-13.1-1", "13.1-1")}
    observed = {(r["argument"], r["role"]) for r in rows["roles"] or [] if r["mapping"] in mappings}
    rows["map_matches"] = observed == set(TRANSFER.items())
    return rows


def construction_links(query):
    """Read the actual variable-bearing event heads, their ordered uses and witnesses.
    Retain self-reference and possessors separately from second participants."""
    return query("""
        WITH examples(head) AS (VALUES
            ('PersonX gives PersonY a book'), ('PersonX gives a book to PersonY'),
            ('PersonX gives ___ to PersonX'), ('PersonX gives ___ to PersonY'),
            ('PersonX gives ___ to PersonX''s friend'), ('PersonX gives it back to PersonY')
        ), keys AS MATERIALIZED (
            SELECT DISTINCT head, id FROM examples
            CROSS JOIN LATERAL unnest(ARRAY[laplace_id(head),laplace_text_id(head)]) id
        ), paths AS MATERIALIZED (
            SELECT k.head,k.id,h.entity,laplace_parts(h.path) parts
            FROM keys k CROSS JOIN LATERAL laplace_holders(ARRAY[k.id], '{}', false, -1::smallint, -1, 1::smallint) h
        ), claims AS MATERIALIZED (
            SELECT p.*, a.witness,s.name,s.lineage FROM paths p
            JOIN attestation a ON a.claim=p.entity AND a.claim<>a.witness
            JOIN laplace_witnesses_named() s USING(witness)
            WHERE name IN ('ATOMIC 2020 Knowledge Graph','ATOMIC10X','ConceptNet')
              AND cardinality(p.parts)=3 AND p.parts[1]=p.id
        ), forms AS MATERIALIZED (
            SELECT k.head, k.id, p.tier, laplace_parts(p.path) AS parts
            FROM keys k JOIN physicality p ON p.entity=k.id
        )
        SELECT json_build_object(
          'forms',(SELECT json_agg(json_build_object('head',head,'id',id::text,'tier',tier,
              'parts',parts::text[], 'labels',ARRAY(SELECT content FROM laplace_labels(parts) ORDER BY i))
              ORDER BY head,tier) FROM forms),
          'links',(SELECT json_agg(json_build_object('head',head,'id',id::text,'claim',entity::text,
              'witness',witness::text,'source',name,'lineage',lineage::text,
              'relation',laplace_text(parts[2]),'tail',laplace_text(parts[3]),
              'recomposed',laplace_compose(parts)=entity)
              ORDER BY head,name,entity) FROM claims));
    """)


def annotation_links(query):
    return query("""
        WITH features AS (
            SELECT key, value, laplace_compose(ARRAY[laplace_id(key),laplace_id(value)]) id
            FROM (VALUES ('PronType','Int'),('Voice','Pass')) v(key,value)
        ), words AS (
            SELECT word,laplace_id(word) id FROM unnest(ARRAY['Who','What','Mary','given','received','gave']) word
        ), probes AS (
            SELECT word, key, value, laplace_compose(ARRAY[w.id,f.id]) claim FROM words w CROSS JOIN features f
            UNION ALL
            SELECT w, r, o, laplace_compose(ARRAY[laplace_id(w),laplace_text_id(r),laplace_id(o)])
            FROM (VALUES ('was','aux:pass','given'), ('did','aux','receive'), ('the','det','book'),
                   ('a','det','book'),('the','det','chefs'),('the','det','answers'),('a','det','ovation'),
                   ('to','case','classes'),('to','case','baseball'),('to','case','Mary'),('from','case','John'),
                   ('a','case','ovation'),('the','case','chefs'),('the','case','answers'),('John','nsubj','gave'), ('Mary','iobj','gave'),('book','obj','gave')) t(w,r,o)
        )
        SELECT coalesce(json_agg(json_build_object('word',word,'key',key,'value',value,'claim',p.claim::text,
          'witness',a.witness::text) ORDER BY word,key,value,a.witness),'[]'::json)
        FROM probes p JOIN attestation a USING(claim)
        JOIN laplace_witnesses_named() s USING(witness) WHERE s.name='Universal Dependencies treebanks';
    """)


def event_links(query):
    """Follow lexical and annotation paths independently of turn ranking."""
    return query("""
        WITH sources AS MATERIALIZED (
            SELECT name, witness, lineage FROM laplace_witnesses_named()
            WHERE name IN ('Universal Dependencies treebanks','PropBank','SemLink','FrameNet','VerbNet')
        ), patterns AS (
            SELECT word, relation, laplace_id(word) AS w, laplace_id(relation) AS r
            FROM unnest(ARRAY['gave','given','give','received','receive']) word
            CROSS JOIN unnest(ARRAY['lemma','sense','predicate']) relation
        ), direct AS MATERIALIZED (
            SELECT p.word, p.relation, p.w, h.entity, laplace_parts(h.path) AS parts, a.witness, s.name
            FROM patterns p
            CROSS JOIN LATERAL laplace_holders(ARRAY[p.w], ARRAY[p.r], false, -1::smallint, -1, 1::smallint) h
            JOIN attestation a ON a.claim=h.entity AND a.claim<>a.witness
            JOIN sources s ON s.witness=a.witness
        ), annotated AS MATERIALIZED (
            SELECT DISTINCT parts[1] example, witness FROM direct
            WHERE name='PropBank' AND relation='predicate' AND parts[3]=w
        ), roles AS MATERIALIZED (
            SELECT x.example, h.entity, laplace_parts(h.path) AS parts, x.witness
            FROM annotated x CROSS JOIN LATERAL laplace_holders(ARRAY[x.example], '{}', false, -1::smallint, -1, 1::smallint) h
            JOIN attestation a ON a.claim=h.entity AND a.witness=x.witness
        ), bindings AS MATERIALIZED (
            SELECT DISTINCT parts[2] slot, witness FROM roles
            JOIN physicality p ON p.entity=parts[2]
            WHERE cardinality(parts)=3 AND parts[1]=example AND cardinality(laplace_parts(p.path))=2
        ), slot_links AS MATERIALIZED (
            SELECT b.slot, h.entity, laplace_parts(h.path) AS parts, a.witness, h.rating, h.matches, h.mask
            FROM bindings b CROSS JOIN LATERAL laplace_holders_with_standings(
                ARRAY[b.slot], '{}', true, -1::smallint, -1::bigint, 1::smallint, NULL::smallint[], 0::smallint) h
            JOIN attestation a ON a.claim=h.entity AND a.witness=b.witness
        )
        SELECT json_build_object(
            'slots',(SELECT json_agg(json_build_object('slot',slot::text, 'id',entity::text, 'witness',witness::text,
                'parts',parts::text[], 'role',laplace_text(slot),'rating',rating,'matches',matches,'mask',mask,
                'labels',ARRAY(SELECT left(content,80) FROM laplace_labels(parts) ORDER BY i)) ORDER BY slot,entity)
                FROM slot_links WHERE parts[1]=slot OR parts[cardinality(parts)]=slot),
            'direct',(SELECT json_agg(json_build_object('word',word,'relation',relation,
                'id',entity::text,'source',name,'witness',witness::text,'parts',parts::text[],
                'from',left(laplace_text(parts[1]),160),'to',left(laplace_text(parts[3]),160)) ORDER BY word,relation,entity,witness)
                FROM direct WHERE cardinality(parts)=3),
            'examples',(SELECT json_agg(json_build_object('example',example::text,'id',entity::text,
                'witness',witness::text,'parts',parts::text[],
                'role',laplace_text(parts[2]),'value',left(laplace_text(parts[3]),120)) ORDER BY example,entity)
                FROM roles WHERE cardinality(parts)=3 AND parts[1]=example));
    """)


def binding_claims(binding):
    """Only selected evidence. Keep alternatives out of attribution and proof."""
    if not binding or "answer_index" not in binding:
        return set()
    ids = {binding["focus_claim"], *binding["mapping_claims"]}
    for frame in (binding["premise"], binding["query"]):
        for item in (frame, *frame["arguments"]):
            ids.update(value for key, value in item.items() if key.endswith("_claim"))
        for a in binding["analyses"]:
            if a["predicate_index"] == frame["predicate_index"]:
                ids.update(value for key, value in a.items() if key.endswith("_claim"))
                ids.update(a.get("determiner_claims", []))
    ids.update(s["claim"] for s in binding["strands"])
    return ids


def verify_binding(case, step, paths):
    b = case.get("binding")
    if not b or step.get("claim_id") or step.get("attribution_input") or step.get("navigation_claim"):
        return False
    if b.get("answer") != step["id"] or b.get("program_id") != case["program_id"]:
        return False
    occurrences = {o["index"]: o for o in case["occurrences"]}
    answer = occurrences[b["answer_index"]]
    start = answer["offset"]
    span = case["prompt"].encode()[start:start + answer["length"]]
    if answer["id"] != step["id"] or span != step["text"].encode():
        return False
    for key in binding_claims(b):
        row = paths.get(key)
        if not row or not row["ordered"] or not row["witnesses"] or not row["matches"] or not row["positive"]:
            return False
        if not row["testimony"] or not all(t["lineage"] and t["trust"] is not None for t in row["testimony"]):
            return False
    strands = b["strands"]
    if not strands or len({s["claim"] for s in strands}) != len(strands):
        return False
    if not all(math.isclose(s["standing"] * s["policy_weight"], s["weight"]) for s in strands):
        return False
    if not math.isclose(math.prod(s["weight"] for s in strands), b["strength"], rel_tol=1e-12):
        return False
    if not math.isclose(min(s["standing"] for s in strands), b["minimum_standing"]):
        return False
    if not math.isclose(step["confidence"], b["minimum_standing"], rel_tol=1e-5):
        return False
    if paths[b["focus_claim"]]["parts"][0] != occurrences[b["focus"]]["id"]:
        return False
    analyses_by_pred = {a["predicate_index"]: a for a in b.get("analyses", [])}
    for f in (b["premise"], b["query"]):
        pred = paths[f["predicate_claim"]]
        sense = paths[f["sense_claim"]]
        verb = occurrences[f["predicate_index"]]["id"]
        analysis = analyses_by_pred.get(f["predicate_index"]) or {}
        if analysis.get("stem_claim"):
            stem = paths[analysis["stem_claim"]]
            if len(stem["parts"]) != 2 or stem["labels"][-1] != "VERB":
                return False
            verb = stem["parts"][0]
        if (pred["parts"][0] != f["example"] or pred["labels"][1] != "predicate"
                or sense["parts"][-1] != f["sense"] or sense["labels"][1] != "sense"):
            return False
        if f.get("source_lexical_claim") or f.get("peer_lexical_claim"):
            if not (f.get("source_lexical_claim") and f.get("peer_lexical_claim")):
                return False
            src = paths[f["source_lexical_claim"]]
            peer = paths[f["peer_lexical_claim"]]
            expected_src = verb
            if f.get("lemma_claim"):
                lemma = paths[f["lemma_claim"]]
                if lemma["parts"][0] != verb or lemma["labels"][1] != "lemma":
                    return False
                expected_src = lemma["parts"][-1]
            if (len(src["parts"]) != 3 or len(peer["parts"]) != 3
                    or src["parts"][1] != peer["parts"][1]
                    or src["parts"][0] != expected_src or peer["parts"][0] != sense["parts"][0]
                    or src["labels"][2].split(" · ")[-1] != peer["labels"][2].split(" · ")[-1]):
                return False
        elif f.get("lemma_claim"):
            lemma = paths[f["lemma_claim"]]
            if lemma["parts"][::2] != [verb, sense["parts"][0]] or lemma["labels"][1] != "lemma":
                return False
        elif verb != sense["parts"][0]:
            return False
        for arg in f["arguments"]:
            claim = paths[arg["argument_claim"]]
            slot = paths[arg["slot_claim"]]
            if (occurrences[arg["index"]]["id"] != arg["id"]
                    or claim["parts"][:2] != [f["example"], arg["slot"]]
                    or slot["parts"][::2] != [f["sense"], arg["slot"]]
                    or slot["labels"][1] != "argument slot"):
                return False
            if "marker_index" in arg:
                marker = occurrences[arg["marker_index"]]["id"]
                if (paths[arg["marker_claim"]]["parts"][0] != marker
                        or paths[arg["marker_claim"]]["labels"][1] != "case"
                        or paths[arg["marker_tag_claim"]]["parts"][0] != marker
                        or paths[arg["marker_tag_claim"]]["labels"][-1] != "ADP"
                        or paths[arg["marker_source_claim"]]["parts"][1] != arg["slot"]):
                    return False

    # Independent path join. An alias must meet a numbered SemLink role, and
    # both the slot-to-class and the slot-to-role claims must be present.
    mapping = {key: paths[key] for key in b["mapping_claims"]}
    pairs = {tuple(row["parts"]): key for key, row in mapping.items() if len(row["parts"]) == 2}

    def roles(f, arg):
        slot = arg["slot"]
        aliases = {row["parts"][-1] for row in mapping.values()
                   if len(row["parts"]) == 3 and row["parts"][:2] == [slot, b["alias_relation"]]}
        if aliases:
            return aliases, True
        labels = set()
        for (sense, cls), key in pairs.items():
            if sense != f["sense"] or (slot, cls) not in pairs:
                continue
            for row in mapping.values():
                if len(row["parts"]) != 3 or row["parts"][0] != key:
                    continue
                label = row["parts"][2]
                if (slot, label) in pairs and row["labels"][1] == "ARG" + paths[slot]["labels"][1]:
                    labels.add(label)
        return labels, False

    p, q = b["premise"], b["query"]
    linked = False
    matched = set()
    found_focus = False
    for want in q["arguments"]:
        hole = want["index"] == b["focus"]
        candidates = []
        for have in p["arguments"]:
            if have["index"] in matched or (not hole and have["id"] != want["id"]):
                continue
            if p["sense"] == q["sense"]:
                if have.get("post_marker") and want.get("post_marker"):
                    if have["post_marker"] != want["post_marker"]:
                        continue
                elif have["slot"] != want["slot"]:
                    continue
            else:
                a, x = roles(p, have)
                c, y = roles(q, want)
                if (x and y) or len(a & c) != 1:
                    continue
                linked |= x or y
            candidates.append(have["index"])
        if len(candidates) != 1:
            return False
        if hole and candidates[0] != b["answer_index"]:
            pron_id = occurrences[candidates[0]]["id"]
            ans_id = occurrences[b["answer_index"]]["id"]
            if b["answer_index"] >= candidates[0]:
                return False
            pron_feats = {paths[s["claim"]]["parts"][1] for s in strands
                          if len(paths[s["claim"]]["parts"]) == 2 and paths[s["claim"]]["parts"][0] == pron_id}
            ans_feats = {paths[s["claim"]]["parts"][1] for s in strands
                         if len(paths[s["claim"]]["parts"]) == 2 and paths[s["claim"]]["parts"][0] == ans_id}
            if not (pron_feats & ans_feats):
                return False
        matched.add(candidates[0])
        found_focus |= hole
    return found_focus and len(matched) >= 2 and (p["sense"] == q["sense"] or linked)


def read_claims(query, cases, witnesses=None):
    # Verify the path that supplied the output separately from the path
    # that nominated it. A navigation claim can be unrelated to the answer.
    ids = {s.get(k) for c in cases for s in c.get("trace", [])
           for k in ("claim_id", "navigation_claim", "lexical_source_claim", "lexical_source_sense", "lexical_target_sense")}
    taxon_sources = set()
    for case in cases:
        b = case.get("binding")
        ids.update(binding_claims(b))
        for step in case.get("trace", []):
            for node in step.get("taxonomy", []):
                ids.update([node.get("claim"), node.get("sense")])
                if node.get("sense"):
                    taxon_sources.add(node["claim"])
            a = step.get("inference")
            if a and a.get("kind") == "class_activity":
                ids.update(v for k,v in a.items() if k not in
                           ("kind","subject","predicate","object","classifier","marker","classifier_concept"))
                ids.add(case["occurrences"][a["predicate"]].get("role_claim"))
        if b and "answer_index" in b:
            for f in (b["premise"], b["query"]):
                ids.update(arg["slot"] for arg in f["arguments"])
    ids.discard(None)
    if not ids:
        return {}
    if not all(isinstance(v, str) and re.fullmatch("[0-9a-f]{32}", v) for v in ids):
        raise ValueError("Malformed claim ID in turn receipt")
    keys = ",".join(f"'{v}'::blake3" for v in sorted(ids))
    where = ""
    standing = "consensus"
    if witnesses is not None:
        if not witnesses or any(not re.fullmatch("[0-9a-f]{32}", w) for w in witnesses):
            raise ValueError("A scoped check requires explicit witness IDs")
        scope = "ARRAY[" + ",".join(f"'{w}'::blake3" for w in sorted(witnesses)) + "]"
        where = f" AND a.witness = ANY({scope})"
        standing = f"laplace_standings_scoped(ARRAY[{keys}],{scope})"
    sources = {s["lexical_source_claim"] for c in cases for s in c.get("trace", []) if s.get("lexical_source_claim")}
    sources.update(taxon_sources)
    extra = ""
    if sources:
        lexical_keys = ",".join(f"'{v}'::blake3" for v in sorted(sources))
        extra = f"""'source_path', CASE WHEN p.entity IN ({lexical_keys}) THEN
            (SELECT laplace_parts(t.path)::text[] FROM physicality t
             WHERE t.entity=(laplace_parts(p.path))[1] AND laplace_compose(laplace_parts(t.path))=t.entity)
            END,"""
    return query(f"""
        WITH ratings AS MATERIALIZED (
            SELECT claim,rating,deviation,matches FROM {standing} WHERE claim IN ({keys})
        )
        SELECT coalesce(json_object_agg(p.entity::text, json_build_object(
            'ordered',laplace_compose(laplace_parts(p.path))=p.entity,
            'parts',laplace_parts(p.path)::text[], {extra}
            'labels',ARRAY(SELECT left(content,120) FROM laplace_labels(laplace_parts(p.path)) ORDER BY i),
            'witnesses',ARRAY(SELECT a.witness::text FROM attestation a
                              WHERE a.claim=p.entity AND a.witness<>a.claim{where} ORDER BY 1),
            'testimony',(SELECT json_agg(json_build_object(
                'witness',a.witness::text,'lineage',coalesce(a.lineage,r.lineage,a.witness)::text,
                'trust',coalesce(a.trust,r.trust),'games',a.games,'score',a.score) ORDER BY a.witness)
                FROM attestation a LEFT JOIN attestation r ON r.claim=a.witness AND r.witness=a.witness
                WHERE a.claim=p.entity AND a.witness<>a.claim{where}),
            'rating',(SELECT rating FROM ratings WHERE claim=p.entity),
            'deviation',(SELECT deviation FROM ratings WHERE claim=p.entity),
            'positive',(SELECT rating>1500 FROM ratings WHERE claim=p.entity),
            'matches',(SELECT matches FROM ratings WHERE claim=p.entity))), '{{}}'::json)
        FROM physicality p WHERE p.entity IN ({keys})
    """)


def verify_taxonomy(case, step, paths):
    """Replay the selected branches, checking each physical edge in its recorded direction."""
    prompt = [item["id"] for item in case["occurrences"]]
    nodes = step["taxonomy"]
    endpoints = [None]
    used = set()
    claims = set()

    def attested(key):
        row = paths[key]
        if not (row["positive"] and row["ordered"] and row["testimony"] and row["matches"]):
            raise ValueError("Missing testimony")
        a, rel, b = row["parts"]
        return a, rel, b

    try:
        for i, node in enumerate(nodes, 1):
            prior, source, direction = node["prior"], node["source"], node["direction"]
            if not (0 <= prior < i and 0 <= source < i):
                return False
            used.update((prior, source))
            if "claim" not in node:
                if direction or not source or "sense" in node:
                    return False
                end = endpoints[source]
            else:
                claims.add(node["claim"])
                a, _, b = attested(node["claim"])
                if "sense" in node:
                    if source or direction or b != node["sense"] or not paths[b]["ordered"]:
                        return False
                    word, _, end = paths[b]["parts"]
                    span = paths[node["claim"]].get("source_path")
                    if word != a or (a not in prompt and not (span and any(
                            prompt[j:j+len(span)] == span for j in range(len(prompt))))):
                        return False
                else:
                    if direction not in (-1, 1) or not source:
                        return False
                    start, end = (a, b) if direction == 1 else (b, a)
                    if start != endpoints[source]:
                        return False
            if prior and end != endpoints[prior]:
                return False
            endpoints.append(end)
        if (not nodes or used - {0} != set(range(1, len(nodes))) or
                endpoints[-1] != step["lexical_concept"] or step["lexical_source_claim"] not in claims):
            return False
        word, _, target = attested(step["claim_id"])
        if step.get("lexical_definition"):
            return word == endpoints[-1] and target == step["id"]
        if target != step["lexical_target_sense"] or not paths[target]["ordered"]:
            return False
        lemma, _, concept = paths[target]["parts"]
        return word == lemma == step["id"] and concept == endpoints[-1]
    except (KeyError, TypeError, ValueError, IndexError):
        return False


def verify_lexical(case, step, paths):
    """Check both attested ends of a lexical projection against the actual prompt."""
    if "taxonomy" in step:
        return verify_taxonomy(case, step, paths)
    left, right = step.get("lexical_source_sense"), step.get("lexical_target_sense")
    entry, exit_ = paths.get(step.get("lexical_source_claim")), paths.get(step.get("claim_id"))
    definition = step.get("lexical_definition") is True
    if not left or bool(right) == definition or left == right or not step.get("lexical_concept"):
        return False
    for row in (entry, exit_):
        if not row or not row["positive"] or not row["ordered"] or not row["testimony"] or len(row["parts"]) != 3:
            return False
    if entry["parts"][2] != left:
        return False
    if definition:
        if exit_["parts"][0] != step["lexical_concept"] or exit_["parts"][2] != step["id"]:
            return False
    elif exit_["parts"][2] != right or entry["parts"][1] != exit_["parts"][1]:
        return False
    for sense, edge in [(left, entry)] + ([] if definition else [(right, exit_)]):
        row = paths.get(sense)
        if not row or not row["ordered"] or len(row["parts"]) != 3:
            return False
        if row["parts"][0] != edge["parts"][0] or row["parts"][2] != step["lexical_concept"]:
            return False
    target = exit_["parts"][2 if definition else 0]
    if target != step["id"] or entry["parts"][0] == target:
        return False
    interval = entry.get("source_path")
    prompt = [item["id"] for item in case["occurrences"]]
    if entry["parts"][0] in prompt:
        return True
    return bool(interval and any(prompt[i:i+len(interval)] == interval for i in range(len(prompt))))


def verify_activity(case, step, paths):
    """Reconstruct the predicate intersection and both taxonomy edges from
    the live scoped rows. A positive terminal alone cannot certify this."""
    a = step["inference"]
    if a.get("kind") != "class_activity":
        return False

    def parts(key):
        row = paths[key]
        if not row["ordered"]:
            raise ValueError("Path does not compose")
        return row["parts"]

    def triple(key):
        row = paths[key]
        if not row["positive"] or not row["testimony"] or not row["matches"] or len(parts(key)) != 3:
            raise ValueError("Missing directed testimony")
        return parts(key)

    def form(word, name):
        if name not in a:
            return word
        left, _, right = triple(a[name])
        if left != word or right == word:
            raise ValueError("Wrong form direction")
        return right

    def sense(entry, key):
        left, label, target = triple(entry)
        word, language, concept = parts(key)
        if target != key or left != word:
            raise ValueError("Unrelated lexical edge")
        return word, label, language, concept

    try:
        i, j, k = (a[field] for field in ("subject", "predicate", "object"))
        occ = case["occurrences"]
        if not 0 <= i < j < k < len(occ) or len({occ[v]["sentence"] for v in [i,j,k]}) != 1:
            return False
        subject = form(occ[i]["id"], "subject_form")
        predicate = form(occ[j]["id"], "predicate_form")
        role = occ[j]["role_claim"]
        if not paths[role]["positive"] or not paths[role]["testimony"]:
            return False
        if parts(role) != [occ[j]["id"], occ[j]["role_id"]] or paths[role]["labels"][1] != "VERB":
            return False
        obj = form(occ[k]["id"], "object_form")
        desc, _, text = triple(a["definition"])
        owner, _, phrase = triple(a["activity"])
        if owner != subject or phrase != a["phrase"] or text != a["description"]:
            return False
        if subject not in parts(text) or occ[k]["id"] not in parts(text):
            return False
        tokens = parts(phrase)
        verb = form(tokens[0], "example_form")
        group, member, pred = triple(a["membership"])
        if pred != predicate or triple(a["example_membership"]) != [group, member, verb]:
            return False
        parent, rel, lang, genus = sense(a["subject_entry"], a["subject_sense"])
        source, up, broad = triple(a["subtype"])
        if (source, broad, parent) != (desc, genus, subject):
            return False
        classifier_keys = {"classifier", "marker", "classifier_entry", "classifier_sense",
                           "classifier_concept", "marker_role"}
        if classifier_keys.intersection(a):
            if not classifier_keys.issubset(a):
                return False
            modifier, marker = a["classifier"], a["marker"]
            if not (0 <= modifier < marker < i and
                    occ[modifier]["sentence"] == occ[marker]["sentence"] == occ[i]["sentence"]):
                return False
            if sense(a["classifier_entry"], a["classifier_sense"]) != (
                    occ[modifier]["id"], rel, lang, a["classifier_concept"]):
                return False
            role = a["marker_role"]
            if (role != occ[marker]["role_claim"] or not paths[role]["positive"] or
                    not paths[role]["testimony"] or paths[role]["labels"][1] != "ADP" or
                    parts(role) != [occ[marker]["id"], occ[marker]["role_id"]]):
                return False
        word, obrel, oblang, specific = sense(a["object_entry"], a["object_sense"])
        general, catrel, catlang, category = sense(a["category_entry"], a["category_sense"])
        if (word, obrel, oblang) != (obj, rel, lang) or (general, catrel, catlang) != (tokens[-1], rel, lang):
            return False
        if triple(a["generalization"]) != [specific, up, category]:
            return False
        return (step["lexical_concept"] == desc and
                sense(step["claim_id"], step["lexical_target_sense"]) == (step["id"], rel, lang, desc))
    except (IndexError, KeyError, TypeError, ValueError):
        return False


def verify_steps(case, paths):
    for step in case.get("trace", []):
        if "attribution_input" in step and step["attribution_input"] != step.get("claim_id"):
            return False
        if step.get("kind") == "bound":
            if not verify_binding(case, step, paths):
                return False
            continue
        if "inference" in step:
            if not verify_activity(case, step, paths):
                return False
        elif any(k.startswith("lexical_") for k in step) and not verify_lexical(case, step, paths):
            return False
        path = paths.get(step.get("claim_id"))
        if not path or not path["ordered"] or not path["witnesses"] or not path["matches"]:
            return False
        if step.get("id") not in path["parts"]:
            return False
    return bool(case.get("trace"))


def mcp_checker(stack, binary, engine, conn, env, scratch):
    """Use the native transport tests' private loopback listener and ephemeral credential."""
    sys.path.insert(0, str(OPS.parent / "Laplace-MCP/tests/deployed"))
    os.environ.update(LAPLACE_ENGINE_SOURCE=str(OPS.parent / "Laplace-Engine"),
                      LAPLACE_LPM=str(binary), LAPLACE_CONNINFO=conn)
    import _lpm
    fixture = SimpleNamespace(scratch=scratch, work=scratch, data=scratch,
                              recipes=Path(env["LAPLACE_RECIPES"]))
    child = dict(env, LAPLACE_ENGINE=str(engine))
    server = stack.enter_context(_lpm.Server(fixture, "role-acceptance", **child))

    def verify(prompt, index, seed, reference):
        args = dict(input=prompt, session=f"transfer-check-{index}", user="transfer-check",
                    read=True, seed=seed, receipt=True)
        request = dict(jsonrpc="2.0", id=index+1, method="tools/call",
                       params=dict(name="turn", arguments=args))
        stats = {}
        for transport in ("stdio", "http"):
            start_ns = time.perf_counter_ns()
            if transport == "stdio":
                payload = _lpm.mcp(fixture, "turn", args, **child)
            else:
                reply = server.request("/mcp", request)
                if reply.get("id") != index+1 or reply.get("result", {}).get("isError", True):
                    raise ValueError("HTTP MCP failed to return the requested turn")
                payload = json.loads(reply["result"]["content"][0]["text"])
            elapsed_ms = (time.perf_counter_ns() - start_ns) / 1e6
            received = payload.get("events", [])
            if payload.get("exit") != 0 or not received or received[-1].get("event") != "work":
                raise ValueError(f"{transport} is missing the complete turn receipt")
            if received[:-1] != reference:
                first = next((n for n, (a, b) in enumerate(zip(received, reference)) if a != b),
                             min(len(received)-1, len(reference)))
                raise ValueError(f"{transport} diverged from CLI at event {first}")
            stats[transport] = dict(elapsed_ms=elapsed_ms, work=received[-1],
                                    identical_events=len(reference))
        return stats
    return verify


def candidate_firmware():
    source = os.environ.get("LAPLACE_RECIPE_ENGINE_SOURCE") or OPS.parent / "Laplace-Engine"
    return (Path(source) / "firmware/program.firmware").resolve(strict=True)


def turn_context(config):
    host = socket.gethostname().split(".")[0].lower()
    if host != config["host"].lower() or config["db"] != "laplace":
        raise ValueError("Unexpected test installation")
    engine = config["engine"]
    share = config.get("share") or engine.parent.parent / ("share" if os.name == "nt" else "share/laplace")
    env = {k: v for k, v in os.environ.items() if not k.startswith(("PG", "LAPLACE_"))}
    env.update(config["connection"], PGCONNECT_TIMEOUT="10", PGCLIENTENCODING="UTF8",
               PGOPTIONS="-c default_transaction_read_only=on -c statement_timeout=60000")
    for name, path in config["artifacts"].items():
        env["LAPLACE_" + name.upper()] = str(path)
    env.update(LAPLACE_RECIPES=str(share / "recipes"), LAPLACE_MANIFEST=str(share / "manifest"),
               LAPLACE_FIRMWARE=str(config.get("firmware", share / "firmware/program.firmware")))
    conn = "host={address} port={port} user={role} dbname={db}".format(**config)
    def query(sql):
        return json.loads(run([str(config["psql"]), "-XwAtq", "-v", "ON_ERROR_STOP=1",
                               "-d", conn, "-f", "-"], env, sql))
    return engine, share, env, conn, query


def read_turn(case, events, ordinal=None, japanese=False):
    expected = case["expected"]
    resolution, = (e for e in events if e["event"] == "resolve")
    if resolution.get("turns_before") != 0:
        raise ValueError("Unexpected history in transfer check session")
    case["prompt_id"] = resolution.get("prompt")
    case["prompt_tier"] = resolution.get("prompt_tier")
    case["occurrences"] = resolution.get("roles")
    case["grounding"] = [e for e in events if e["event"] == "grounding"]
    case["binding"] = next((e for e in events if e["event"] == "binding"), None)
    case["expected_index"] = ordinal
    case["frontier"] = next((e for e in events if e["event"] == "frontier"), None)
    case["policy"] = {k: resolution.get(k) for k in ("scoped", "fan", "hops", "scope_count", "elect")}
    result, = (e for e in events if e["event"] == "realize")
    final, = (e for e in events if e["event"] == "witness")
    if final.get("witnessed") is not False:
        raise ValueError("Missing read-only disposition")
    steps = [e for e in events if e["event"] == "step"]
    case.update(text=result["text"], disposition=result["disposition"], steps=len(steps),
                trace=steps, obligations=[e for e in events if e["event"] == "obligations"],
                **{k: result.get(k) for k in ("firmware_id", "program_id", "decision_id")})
    abstained = case["disposition"].startswith("abstained")
    if expected is None:
        reason = (case["binding"] or {}).get("reason")
        case["abstention_reason"] = reason
        case["matched"] = bool(abstained and case["text"] == "" and reason and
                               reason == case["disposition"] and
                               "multiple interrogative bindings" not in reason)
    else:
        answer = case["text"].strip().rstrip(".").strip()
        case["matched"] = case["disposition"].startswith("complete") and (
            answer == expected or (expected == "book" and answer == "a book"))
    if japanese:
        case["predicate_spans"] = list(predicate_spans(case))
    if ordinal is not None:
        case["matched"] &= (case["binding"] or {}).get("answer_index") == ordinal


def evaluate(config, coverage_only, variants=False, japanese=False, mcp=None):
    engine, share, env, conn, query = turn_context(config)
    host = config["host"].lower()
    report = dict(host=host, engine=sha256(engine), executable=str(engine), profile=env["LAPLACE_FIRMWARE"], seed=1, cases=[], errors=[],
                  revisions=config.get("revisions"), firmware=sha256(Path(env["LAPLACE_FIRMWARE"])))
    names = {}
    for folder in ("unicode", "iso-639", "cili", "open-english-wordnet", "open-multilingual-wordnet", "propbank", "verbnet", "framenet",
                   "semlink", "verbatlas", "framebase", "universal-dependencies", "predicate-matrix",
                   "conceptnet", "wiktionary", "tatoeba", "opensubtitles", "atomic-2020", "atomic-10x"):
        recipe = share / "recipes" / folder / "source"
        labels = re.findall("^witness (.+)$", recipe.read_text(encoding="utf8"), re.M) if recipe.is_file() else []
        if labels:
            names[labels[0]] = folder
        else:
            report.setdefault("undeclared", []).append(folder)
    labels = ",".join(f"convert_from(decode('{s.encode().hex()}','hex'),'UTF8')" for s in names)
    try:
        report["coverage"] = query(f"""
            SELECT json_build_object('extension',extversion,'database',current_database(),
                'witnesses',(SELECT json_agg(json_build_array(name,witness::text,lineage::text) ORDER BY name)
                    FROM laplace_witnesses_named()
                    WHERE name IN ({labels or 'NULL'})),
                'give_roleset', EXISTS (SELECT FROM entity WHERE id=laplace_id('give.01')))
              FROM pg_extension WHERE extname='laplace';""")
    except (ValueError, RuntimeError, subprocess.TimeoutExpired) as exc:
        report["errors"].append(str(exc))
    try:
        report["joins"] = transfer_map(query)
        report["event_links"] = event_links(query)
        report["constructions"] = construction_links(query)
        report["annotations"] = annotation_links(query)
        report["masks"] = query("""
            SELECT json_object_agg(w, json_build_object(
                'entity', e.id::text, 'mask', to_hex(e.mask),
                'upos', to_hex(e.mask & laplace_mask_field('upos')),
                'noun', laplace_mask_has_value(e.mask,'upos','NOUN'),
                'verb', laplace_mask_has_value(e.mask,'upos','VERB')))
            FROM unnest(ARRAY['gave','give','book','Book','rake','Mary','John','received']) w
            LEFT JOIN entity e ON e.id=laplace_id(w);
        """)
    except (ValueError, RuntimeError, subprocess.TimeoutExpired) as exc:
        report["errors"].append(str(exc))
    if coverage_only:
        if japanese:
            report["language"] = language_evidence(query)
        print(json.dumps(report, ensure_ascii=True), flush=True)
        return int(bool(report["errors"]) or not report.get("joins", {}).get("map_matches"))
    with tempfile.TemporaryDirectory(prefix="laplace-roles-") as tmp, ExitStack() as stack:
        if mcp:
            report["mcp"] = sha256(mcp)
            check_transport = mcp_checker(stack, mcp, engine, conn, env, Path(tmp))
        tests = [(prompt, expected, None) for prompt, expected in CASES]
        if variants:
            tests.extend(VARIANTS)
        if japanese:
            tests = JAPANESE
        for i, (prompt, expected, ordinal) in enumerate(tests):
            receipt = Path(tmp) / f"turn-{i}.jsonl"
            case = dict(prompt=prompt, expected=expected)
            report["cases"].append(case)
            try:
                # Process startup, connection, read-only turn and receipt write. Keep the
                # independent SQL checks and subsequent receipt parsing outside this clock.
                start_ns = time.perf_counter_ns()
                run([str(engine), "turn", "-d", conn, "--read", "--firmware", env["LAPLACE_FIRMWARE"],
                     "--seed", str(report["seed"]),
                     "--as", "transfer-check", "--session", f"transfer-check-{i}",
                     "--receipt", str(receipt), prompt], env)
                case["cli_elapsed_ms"] = (time.perf_counter_ns() - start_ns) / 1e6
                events = [json.loads(line) for line in receipt.read_text(encoding="utf8").splitlines()]
                read_turn(case, events, ordinal, japanese)
                if mcp:
                    case["mcp"] = check_transport(prompt, i, report["seed"], events)
            except (AssertionError, OSError, KeyError, ValueError, RuntimeError, subprocess.TimeoutExpired) as exc:
                case["error"] = str(exc)
                if isinstance(exc, subprocess.TimeoutExpired):
                    break
    if japanese:
        try:
            language = report["language"] = language_evidence(query, report["cases"])
            for i, case in enumerate(report["cases"]):
                if "predicate_spans" in case:
                    case["input_verified"] = case["prompt_id"] == language["prompts"][i]
                    case["matched"] &= case["input_verified"]
                    align_forms(case, language["forms"] or [])
        except (ValueError, RuntimeError, subprocess.TimeoutExpired) as exc:
            report["errors"].append(str(exc))
    try:
        report["claims"] = read_claims(query, report["cases"])
        for case in report["cases"]:
            case["step_claims_verified"] = verify_steps(case, report["claims"])
    except (ValueError, RuntimeError, subprocess.TimeoutExpired) as exc:
        report["errors"].append(str(exc))
    print(json.dumps(report, ensure_ascii=True), flush=True)
    return int(bool(report["errors"]) or not report.get("joins", {}).get("map_matches")
               or len(report["cases"]) != len(tests)
               or any(not c.get("matched") or (c["expected"] and not c["step_claims_verified"]) for c in report["cases"]))


def compare(include_cloud, coverage_only, variants, japanese):
    sys.path.insert(0, str(OPS / "installation"))
    from linux_job import execute, package
    hosts = ["hart-server"] + (["hart-cloud"] if include_cloud else [])
    status = 0
    for host in [*hosts, "hart-desktop"]:
        try:
            if host == "hart-desktop":
                status |= evaluate(desktop(), coverage_only, variants, japanese)
            else:
                files = ["acceptance/role_evidence.py", *linux_files(host)]
                job = execute(host, package("Laplace-Operations", OPS, files),
                              ["python3", "-B", "acceptance/role_evidence.py", "--host", host,
                               *(["--coverage-only"] if coverage_only else []),
                               *(["--variants"] if variants else []), *(["--japanese"] if japanese else [])],
                              timeout=420, capture=False)
                status |= int(job.returncode != 0)
        except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as exc:
            print(f"{host}: {exc}", file=sys.stderr)
            status = 1
    return status


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--host", choices=["hart-server", "hart-cloud"])
    mode.add_argument("--include-cloud", action="store_true")
    mode.add_argument("--desktop", action="store_true", help="Use only the installed Windows client and firmware")
    mode.add_argument("--candidate", type=Path, help="Test a Windows build and checkout firmware against the installed development database and ROMs")
    suites = parser.add_mutually_exclusive_group()
    suites.add_argument("--japanese", action="store_true", help="Exercise Japanese and mixed-punctuation prompts")
    suites.add_argument("--variants", action="store_true", help="Also verify unseen participants, ordinals, competing events and unsupported questions")
    parser.add_argument("--coverage-only", action="store_true", help="Read the source map without running turns")
    parser.add_argument("--mcp", type=Path, help="Compare Windows CLI receipts with lpm stdio and authenticated loopback HTTP")
    args = parser.parse_args()
    if args.mcp and (not (args.desktop or args.candidate) or args.coverage_only):
        parser.error("--mcp requires --desktop or --candidate and executable turns")
    if args.desktop:
        config = desktop()
        if args.mcp and args.mcp.resolve(strict=True) != config["engine"].with_name("lpm.exe").resolve(strict=True):
            parser.error("--desktop requires lpm from the same installed release")
        sys.exit(evaluate(config, args.coverage_only, args.variants, args.japanese, args.mcp))
    if args.candidate:
        config = desktop()
        config["share"] = config["engine"].parent.parent / "share"
        config["engine"] = args.candidate.resolve(strict=True)
        config["firmware"] = candidate_firmware()
        config.pop("revisions")  # Installed revision metadata cannot describe a development build.
        sys.exit(evaluate(config, args.coverage_only, args.variants, args.japanese, args.mcp))
    sys.exit(evaluate(linux(args.host), args.coverage_only, args.variants, args.japanese) if args.host
             else compare(args.include_cloud, args.coverage_only, args.variants, args.japanese))
