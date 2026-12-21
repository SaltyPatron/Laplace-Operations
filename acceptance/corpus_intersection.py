"""Cross-source checks for real aligned corpora. Emits no subtitle text."""
import argparse
import collections
import csv
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile
import time
import uuid
import zipfile
from ud_tree_integrity import words, text_ids
from workspace_integrity import Snapshot, array


def read_arcs(db, pattern):
    """Return the stored relation and attachment, checking the declared mask layout."""
    manifest=Path(__file__).resolve().parents[2]/"Laplace-Native"/"manifest"
    def entries(path):
        with path.open(encoding="utf-8-sig") as source:
            yield from csv.DictReader((line for line in source if not line.startswith("#")),delimiter="\t")
    bank=next(b for b in entries(manifest/"banks.tsv") if b["bank"]=="deprel")
    slots={v["id"]:int(v["slot"]) for v in entries(manifest/"slots/deprel.tsv")}
    rows=db.rows(f"""SELECT json_build_array(a.ordinal,(laplace_parts(a.path))[1],
                 laplace_text((laplace_parts(a.path))[1]),laplace_text((laplace_parts(a.path))[2]),a.mask)
             FROM laplace_physicalities({array([pattern])}) p
             CROSS JOIN LATERAL laplace_physicalities(laplace_parts(p.path)) a ORDER BY a.ordinal""")
    output=[]
    for ordinal,identifier,relation,offset,mask in rows:
        encoded=(mask>>int(bank["offset"])) & ((1<<int(bank["width"]))-1)
        if identifier in slots and encoded!=slots[identifier]+1:
            raise ValueError(f"wrong dependency mask at {ordinal} for {relation}, {encoded}")
        output.append([relation,int(offset)])
    return output


def rank_dependencies(db, witness, query, alternate, pattern, axes):
    """Rank all attested dependency paths in the test population, excluding the query sentence."""
    start=time.monotonic()
    inputs=array([witness,query,pattern])
    result=db.rows(f"""WITH args AS (SELECT {inputs} AS ids),
      claims AS MATERIALIZED (
        SELECT a.games,a.tokens,c.entity AS claim, v.parts[1] AS sentence, v.parts[3] AS pattern
        FROM args,laplace_containers(ARRAY[laplace_id('deprel')],'{{}}'::smallint[]) c
        CROSS JOIN LATERAL (SELECT laplace_parts(c.path) AS parts) v
        JOIN attestation a ON a.claim=c.entity
        WHERE a.witness=args.ids[1] AND a.games>0 AND cardinality(v.parts)=3
          AND v.parts[2]=laplace_id('deprel') AND v.parts[1]<>args.ids[2]),
      curves AS MATERIALIZED (
        SELECT entity, ST_GeomFromEWKB(curve_ewkb) AS g FROM laplace_curves(
          ARRAY(SELECT pattern FROM claims UNION SELECT ids[3] FROM args))),
      scores AS (
        SELECT sentence,claim,pattern,games,tokens,ST_NPoints(y.g) n,laplace_frechet4d(x.g,y.g) d
        FROM args JOIN curves x ON x.entity=args.ids[3]
        CROSS JOIN claims LEFT JOIN curves y ON y.entity=claims.pattern)
      SELECT json_build_array(sentence,claim,pattern,n,d,games,tokens) FROM scores ORDER BY d NULLS LAST,pattern,sentence,claim""")
    seconds=time.monotonic()-start
    ranks=[i for i,row in enumerate(result,1) if row[0]==alternate and row[2]==pattern and row[4]==0]
    if not ranks or not result or result[0][4]!=0:
        raise ValueError("shared grammatical structure missing from ranked retrieval")
    nonexact=next((row for row in result if row[2]!=pattern and row[4] is not None),None)
    if not nonexact:
        raise ValueError("no distinct trajectory measured")
    expected=[[rel,offset] for _,rel,offset in axes]
    original=read_arcs(db,pattern)
    nearby=read_arcs(db,nonexact[2])
    if original!=expected:
        raise ValueError("original dependency analysis did not survive publication")
    return dict(query_arcs=original,nearest_arcs=nearby,
                same_positions=[i for i,(a,b) in enumerate(zip(original,nearby),1) if a==b],
                games=sum(row[5] for row in result),tokens=sum(row[6] for row in result),examined=len(result),measured=sum(row[4] is not None for row in result),
                identical=sum(row[2]==pattern for row in result),zero_distance=sum(row[4]==0 for row in result),
                distinct_patterns=len({row[2] for row in result}),alternate_rank=ranks[0],
                nearest_other=nonexact,elapsed_ms=round(seconds*1000,2))


def publish(args, root, ud, subtitle_files, text, other, translation, axes, control):
    """Keep the ordinary recipes and their distinct source names in a fresh fixture database."""
    conn = os.environ["LAPLACE_CONNINFO"]
    if not re.search(r"(?:^| )host=HART-DESKTOP(?: |$)",conn,re.I) or not re.search(r"(?:^| )dbname=laplace(?: |$)", conn):
        raise ValueError("isolated fixture requires the desktop connection")
    name = "lp_intersection_" + uuid.uuid4().hex
    target = re.sub(r"(?<!\S)dbname=laplace(?= |$)", "dbname="+name, conn)
    if target == conn or len(re.findall(r"(?<!\S)dbname=", conn)) != 1:
        raise ValueError("expected a single isolated fixture target")
    admin = [os.environ["PSQL"],"-Xqw","-v","ON_ERROR_STOP=1","-d",conn,"-c"]
    env = dict(os.environ,LAPLACE_WORK=str(root/"work"),LAPLACE_DATA=str(root),
               LAPLACE_INGEST_ONE="1",LAPLACE_CONNINFO=target)
    env.pop("PGOPTIONS",None)
    with Snapshot() as desktop:
        for setting,variable in (("tier0","LAPLACE_TIER0"),("highway","LAPLACE_HIGHWAY"),
                                 ("flags","LAPLACE_FLAGS"),("chess","LAPLACE_CHESS")):
            path,=desktop.rows(f"SELECT to_json(current_setting('laplace.{setting}'))")
            if not Path(path).is_file():
                raise ValueError("missing installed cache "+setting)
            env[variable]=path
    book = root/"UD-Treebanks"/"ud-treebanks-fixture"
    pair = root/"OpenSubtitles"
    for directory,files in [(book,[ud]),(pair,subtitle_files)]:
        directory.mkdir(parents=True)
        for file in files:
            (directory/file.name).write_bytes(file.read_bytes())
    population=0
    if args.population:
        with (book/"population.conllu").open("w",encoding="utf-8",newline="\n") as examples_out:
            for row in sentences_raw(args.population):
                if any("# text = "+s in row.splitlines() for s in (text,other,control[0])):
                    continue
                if len(words(row))<2:
                    continue
                examples_out.write(row+"\n\n")
                population+=1
    subprocess.run(admin+["CREATE DATABASE "+name],env=env,check=True)
    try:
        for operation in (["deploy","--configure-server-cache"],["ingest","universal-dependencies"],["ingest","opensubtitles"]):
            result = subprocess.run([str(args.engine),operation[0],"-d",target,operation[1]],
                                    env=env,capture_output=True,timeout=120)
            if result.returncode:
                raise RuntimeError(" ".join(operation)+" failed: "+result.stderr.decode("utf-8","replace")[-400:])
        os.environ["LAPLACE_CONNINFO"] = target
        with Snapshot() as db:
            witnesses = dict(db.rows("SELECT json_build_array(name,witness) FROM laplace_witnesses_named()"))
            grammar, parallel = witnesses["Universal Dependencies treebanks"], witnesses["OpenSubtitles"]
            labels=[text,other,control[0],translation,"translation","upos","deprel"]
            for pos,rel,offset in axes+control[2]:
                labels.extend([pos,rel,str(offset)])
            ids = text_ids(db, labels)
            def compose(parts):
                return db.rows(f"SELECT to_json(laplace_compose({array(parts)}))")[0]
            tags=compose([ids[pos] for pos,_,_ in axes])
            arcs=compose([compose([ids[rel],ids[str(offset)]]) for _,rel,offset in axes])
            changed=compose([compose([ids[rel],ids[str(offset)]]) for _,rel,offset in control[2]])
            comparison=compose([ids[pos] for pos,_,_ in control[2]])
            if changed==arcs:
                raise ValueError("different attachments must have different identities")
            expected={}
            for sent in (text,other):
                for name_id,layer in ((ids["upos"],tags),(ids["deprel"],arcs)):
                    expected[compose([ids[sent],name_id,layer])]=grammar
            for sent in (text,other):
                claim=compose([ids[translation],ids["translation"],ids[sent]])
                if sent==text:
                    expected[claim]=parallel
                else:
                    negative=claim
            actual=db.rows(f"""SELECT json_build_array(claim,source,context,occurrences) FROM
                laplace_testimony({array([*expected,negative])},{array([grammar,parallel])}) ORDER BY claim,source""")
            if len(expected)!=5 or len(actual)!=len(expected) or any(
                    expected.get(key)!=source or not context or n!=1 for key,source,context,n in actual):
                raise ValueError(f"testimony differs: {actual} expected {expected}")
            # Discover the same stored translation from either end. Require
            # one oriented claim, witnessed once, even with duplicate inputs.
            aligned = compose([ids[translation],ids["translation"],ids[text]])
            for anchor in (ids[translation], ids[text]):
                edges = db.rows(f"""SELECT DISTINCT jsonb_build_array(entity,
                        (laplace_parts(path))[1], (laplace_parts(path))[3])
                    FROM laplace_physicalities(ARRAY(SELECT entity FROM
                        laplace_containers({array([anchor])},'{{}}'::smallint[])))
                    WHERE (laplace_parts(path))[2]=laplace_id('translation')""")
                if edges != [[aligned, ids[translation], ids[text]]]:
                    raise ValueError("translation containment lost the oriented edge")
            # Start with only the shared grammatical pattern and discover its
            # sentences using the actual indexed reverse containment path.
            recovered=db.rows(f"""SELECT to_json((laplace_parts(path))[1]) FROM
                laplace_physicalities(ARRAY(SELECT entity FROM laplace_containers({array([arcs])},'{{}}'::smallint[])))
                WHERE (laplace_parts(path))[2]=laplace_id('deprel')""")
            if not {ids[text],ids[other]}.issubset(recovered):
                raise ValueError("shared axis did not retrieve both sentence identities")
            changed_claim=compose([ids[control[0]],ids["deprel"],changed])
            if db.rows(f"SELECT to_json(source) FROM laplace_testimony({array([changed_claim])},{array([grammar])})")!=[grammar]:
                raise ValueError("missing source testimony for the comparison sentence")
            # Resolve each occurrence's real 4D coordinate before measuring.
            # Require complete curves, including equal and repeated elements.
            curves=[tags,tags,comparison,arcs,arcs,changed,ids[text],ids[other],ids[control[0]]]
            distances=db.rows(f"""WITH c AS MATERIALIZED (
                SELECT i,ST_GeomFromEWKB(curve_ewkb) g FROM laplace_curves({array(curves)}))
              SELECT json_build_array(x.i,y.i,ST_NPoints(x.g),ST_NPoints(y.g),laplace_frechet4d(x.g,y.g))
              FROM c x JOIN c y ON y.i IN (x.i+1,x.i+2) WHERE x.i IN (1,4,7) ORDER BY x.i,y.i""")
            if len(distances)!=6 or any(d is None or (i<7 and (nx!=len(axes) or ny!=len(axes)))
                                         for i,j,nx,ny,d in distances):
                raise ValueError(f"incomplete coordinate curves {distances}")
            if distances[0][4]!=0 or distances[2][4]!=0:
                raise ValueError("identical coordinate sequences changed")
            ranking=rank_dependencies(db,grammar,ids[text],ids[other],arcs,axes)
            if ranking["tokens"]!=population+2:
                raise ValueError("record count disagrees with the measured dependency testimony")
            return dict(translation_claim=aligned, translation_endpoints=2, ranking=ranking,
                        additional_records=population,frechet=distances,control=ids[control[0]],control_arc=changed,
                        sentence=ids[text],alternate=ids[other],upos=tags,deprel=arcs,
                        testimonies=actual,negative=negative,reverse_matches=sorted(recovered))
    finally:
        os.environ["LAPLACE_CONNINFO"]=conn
        subprocess.run(admin+["DROP DATABASE "+name],env=env,check=True)



def sentences(treebank):
    files = [treebank] if treebank.is_file() else sorted(treebank.glob("*.conllu"))
    if not files:
        raise ValueError("treebank needs a CoNLL-U file or directory containing .conllu files")
    for file in files:
        data = file.read_text(encoding="utf-8-sig")
        for record in re.split(r"\n\n+", data.strip()):
            text = next((s[9:] for s in record.splitlines() if s.startswith("# text = ")), "")
            if not text:
                continue
            rows = words(record)
            if not rows or len(rows) != sum(not s.startswith("#") for s in record.splitlines()):
                continue
            fields = [s.split("\t") for s in record.splitlines() if not s.startswith("#")]
            axes = tuple((f[3], f[7], int(f[6])-int(f[0]) if f[6]!="0" else 0) for f in fields)
            if any(":" in rel or pos=="_" or rel=="_" for pos, rel, _ in axes):
                continue
            yield text, (record, axes)


def examples(args):
    examples = dict(sentences(args.treebank))
    groups = collections.defaultdict(list)
    for text, (_, axes) in examples.items():
        groups[axes].append(text)
    paired = {}
    with args.lead.open(encoding="utf-8-sig") as a, args.partner.open(encoding="utf-8-sig") as b:
        for i, (lead, partner) in enumerate(zip(a,b,strict=True),1):
            text, other = lead.rstrip("\r\n"), partner.rstrip("\r\n")
            if text in examples and other and text!=other and len(groups[examples[text][1]])>1:
                paired.setdefault(text,(i,other))
    if not paired:
        raise ValueError("no shared sentence with a second example of its analysis")
    text = max(paired, key=lambda s:(len(examples[s][1]),s))
    axes = examples[text][1]
    alternate = next(t for t in groups[axes] if t!=text)
    different=[(t,r,a) for t,(r,a) in examples.items() if len(a)==len(axes)
               and any(x[2]!=y[2] for x,y in zip(a,axes))]
    control=min(different,key=lambda row:(sum(x[0]!=y[0] for x,y in zip(row[2],axes)),
            sum(x[1]!=y[1] for x,y in zip(row[2],axes)),sum(x[2]!=y[2] for x,y in zip(row[2],axes)),row[0]))
    return text, alternate, paired[text], examples[text][0], examples[alternate][0], axes, control


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    client = ap.add_mutually_exclusive_group(required=True)
    client.add_argument("--engine", type=Path)
    client.add_argument("--desktop", action="store_true", help="Use the verified installed Windows operator and SSPI")
    for name in ("treebank","lead","partner","deep"):
        ap.add_argument("--"+name, type=Path, required=True)
    ap.add_argument("--population",type=Path,help="CoNLL-U population for the fixture's ranked retrieval")
    ap.add_argument("--fixture",action="store_true",help="also publish and check in an isolated desktop database")
    ap.add_argument("--packaging", choices=("loose", "zip", "both"), default="loose",
                    help="Package the same real aligned example for the installed ingestion path")
    args = ap.parse_args()
    if args.population and not args.fixture:
        ap.error("--population requires --fixture")
    if args.desktop:
        from installed_parity import desktop
        from role_evidence import turn_context
        config = desktop()
        engine, _, env, conn, _ = turn_context(config)
        # turn_context normally enforces read-only queries. The fixture
        # deploys only to a generated database under the desktop guard.
        env.pop("PGOPTIONS", None)
        for key in set(os.environ) - env.keys():
            if key.startswith(("PG", "LAPLACE_")):
                del os.environ[key]
        os.environ.update(env, LAPLACE_CONNINFO=conn, PSQL=str(config["psql"]))
        args.engine = engine
    text, other, (line, translation), first, second, axes, control = examples(args)
    with tempfile.TemporaryDirectory(prefix="laplace-intersection-") as directory:
        root = Path(directory)
        def read(source, files, mode="--claims-tsv"):
            result = subprocess.run([str(args.engine),"ingest",mode,"-s",source,*map(str,files)],
                env=dict(os.environ,LAPLACE_WORK=str(root/"work"),LAPLACE_DATA=str(root),LAPLACE_INGEST_ONE="1"),
                capture_output=True,timeout=150)
            if result.returncode:
                raise RuntimeError(f"{source} failed ({result.returncode}): "+result.stderr.decode("utf-8","replace")[-400:])
            return result.stdout.decode("utf-8","replace")
        def claims(source, files):
            return [tuple(line.split("\t")[3:]) for line in read(source,files).splitlines() if line.startswith("claim\t")]
        ud = root/"shared.conllu"
        ud.write_text(first+"\n\n"+second+"\n\n",encoding="utf-8",newline="\n")
        linguistic = claims("universal-dependencies",[ud])
        def layer(s, rel):
            matches=[c[2] for c in linguistic if len(c)==3 and c[:2]==(s,rel)]
            if len(matches)!=1:
                raise ValueError(f"expected one {rel} claim, received {len(matches)}")
            return matches[0]
        for name in ("upos","deprel"):
            if layer(text,name)!=layer(other,name):
                raise ValueError("lexical substitution changed "+name)
        for record in (first,second):
            rows=words(record)
            for s in record.splitlines():
                if s.startswith("#"): continue
                f=s.split("\t")
                if f[3]=="PUNCT": continue
                claim=(f[1],f[7],rows[int(f[6])][0]) if f[6]!="0" else (f[1],f[7])
                if claim not in linguistic:
                    raise ValueError("direct lexical dependency missing")
        lead, partner = root/args.lead.name, root/args.partner.name
        lead.write_text(text+"\n", encoding="utf-8", newline="\n")
        partner.write_text(translation+"\n", encoding="utf-8", newline="\n")
        subtitle_files = [lead, partner]
        subtitles = claims("opensubtitles", subtitle_files)
        if args.packaging != "loose":
            archive = root / (lead.name.split(".")[1] + ".txt.zip")
            with zipfile.ZipFile(archive, "w", compression=zipfile.ZIP_DEFLATED) as package:
                for side in (partner, lead):
                    package.write(side, side.name)
            subtitle_files = [archive] + (subtitle_files if args.packaging == "both" else [])
            packed = claims("opensubtitles", subtitle_files)
            if collections.Counter(packed) != collections.Counter(subtitles):
                raise ValueError("packaging changed translation or language testimony")
        if (translation,"translation",text) not in subtitles or (translation,"translation",other) in subtitles:
            raise ValueError("aligned translation was lost or transferred to a different example")
        if any(len(c)>1 and c[1] not in ("translation","language") for c in subtitles):
            raise ValueError("unexpected subtitle assertion")
        deep = max(sentences_raw(args.deep),key=lambda s:len(words(s)))
        example=root/"deep.conllu"
        example.write_text(deep+"\n\n",encoding="utf-8",newline="\n")
        dump=read("universal-dependencies",[example],"--entities")
        heights=[int(x) for x in re.findall(r"^  tier (\d+)\s+.*? parts ",dump,re.M)]
        if not heights:
            raise ValueError("missing physicality measurements")
        if args.fixture:
            with ud.open("a",encoding="utf-8",newline="\n") as augmented:
                augmented.write(control[1]+"\n\n")
        publication=publish(args,root,ud,subtitle_files,text,other,translation,axes,control) if args.fixture else None
        print(json.dumps(dict(publication=publication,engine=hashlib.sha256(args.engine.read_bytes()).hexdigest(),
              subtitle_line=line, shared_sentence_sha256=hashlib.sha256(text.encode()).hexdigest(),
              other_sentence_sha256=hashlib.sha256(other.encode()).hexdigest(),
              tokens=len(axes), lexical_claims_checked=True, matching_layers=["upos","deprel"],
              packaging=args.packaging, translation_pair_only=True, subtitle_claims=len(subtitles),
              deep_words=len(words(deep)),deep_max_tier=max(heights),deep_compositions=len(heights))))


def sentences_raw(path):
    return re.split(r"\n\n+",path.read_text(encoding="utf-8-sig").strip())


if __name__=="__main__":
    main()
