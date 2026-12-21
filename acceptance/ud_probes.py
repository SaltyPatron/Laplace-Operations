"""Check which UD distinctions survive the installed reader. No admission."""
import json
import os
import re
from pathlib import Path
import subprocess
import sys
import tempfile
from corpus_plan import OPS, installed
from workspace_integrity import Snapshot

# Change one relation or occurrence at a time, holding the surface fixed.
BASE = """# text = Cats run and jump
1\tCats\tcat\tNOUN\t_\tNumber=Plur\t2\tnsubj\t2:nsubj\t_
2\trun\trun\tVERB\t_\t_\t0\troot\t0:root\t_
3\tand\tand\tCCONJ\t_\t_\t4\tcc\t4:cc\t_
4\tjump\tjump\tVERB\t_\t_\t2\tconj\t2:conj\t_

"""
REPEAT = """# text = run run run
1\trun\trun\tVERB\t_\t_\t0\troot\t_\t_
2\trun\trun\tVERB\t_\t_\t1\tconj\t_\t_
3\trun\trun\tVERB\t_\t_\t1\tconj\t_\t_

"""


def probe():
    revision, share, engine, env = installed()
    result = {}
    def read(path, data, source="universal-dependencies"):
        path.write_text(data, encoding="utf-8")
        proc = subprocess.run([engine, "ingest", "--claims-tsv", "-j", "1", "-s", source, str(path)],
                              env=env, capture_output=True, text=True, timeout=60)
        lines = proc.stdout.splitlines()
        return dict(exit=proc.returncode, records=[s.split("\t")[3] for s in lines if s.startswith("record\t")],
                    claims=[s.split("\t")[3:] for s in lines if s.startswith("claim\t")],
                    rejected=(proc.stderr + proc.stdout)[-320:] if proc.returncode else "")
    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder) / "probe.conllu"
        env["LAPLACE_WORK"] = folder
        for name, record in {
            "enhanced": BASE.replace("2:nsubj","2:nsubj|4:nsubj"),
            "basic": BASE.replace("2\tnsubj\t2:nsubj","4\tnsubj\t4:nsubj"),
            "lemma": BASE.replace("\tcat\t","\tfeline\t"),
            "renumber": "# sent_id = 123\n" + BASE,
            "cycle": BASE.replace("2\tconj","3\tconj"),
            "two_roots": BASE.replace("2\tconj","0\troot"),
            "missing_pos": BASE.replace("\tNOUN\t","\t_\t"),
            "missing_head": BASE.replace("\t2\tnsubj","\t_\tnsubj"),
            "repeat_head": REPEAT.replace("3\trun\trun\tVERB\t_\t_\t1","3\trun\trun\tVERB\t_\t_\t2"),
        }.items():
            key = "repeat" if name=="repeat_head" else "control"
            if key not in result:
                result[key] = read(path, REPEAT if key=="repeat" else BASE)
                if result[key]["exit"] or not result[key]["records"]:
                    raise RuntimeError(result[key])
            prev = result[key]
            current = read(path, record)
            result[name] = dict(exit=current["exit"], record_equal=current["records"]==prev["records"],
                claims_equal=current["claims"]==prev["claims"], added=[x for x in current["claims"] if x not in prev["claims"]],
                removed=[x for x in prev["claims"] if x not in current["claims"]], error=current["rejected"])
        # Real publisher record. A surface form, a basic arc and a separate enhanced subtype.
        raw = next(Path(env["LAPLACE_DATA"]).glob("UD-Treebanks/ud-treebanks-*/UD_English-EWT/en_ewt-ud-dev.conllu"))
        first = raw.read_text().split("\n\n",1)[0] + "\n\n"
        result["ewt"] = read(path, first)
        if "4:obl:from" in first:
            simple = read(path, first.replace("4:obl:from", "4:obl"))
            result["ewt_without_subtype"] = dict(exit=simple["exit"],
                delta=[claim for claim in result["ewt"]["claims"] if claim not in simple["claims"]])
        deep = next(Path(env["LAPLACE_DATA"]).glob("UD-Treebanks/ud-treebanks-*/UD_Sanskrit-Vedic/sa_vedic-ud-test.conllu"))
        records = deep.read_text().strip().split("\n\n")
        # The maximum-depth path identified independently in the 2.18 audit.
        if "ud-treebanks-v2.18" in deep.parts:
            path.write_text(records[227] + "\n\n", encoding="utf-8")
            entities = subprocess.check_output([engine,"ingest","--entities","-j","1","-s","universal-dependencies",str(path)],
                                              env=env)
            decoded = entities.decode('utf-8','surrogateescape')
            heights = [int(x) for x in re.findall(r"^  tier (\d+)\s+.*? parts ",decoded,re.M)]
            result["deep"] = dict(record=228, invalid_output_bytes=sum(0xdc80<=ord(c)<=0xdcff for c in decoded), max_tier=max(heights), compositions=len(heights))
    os.environ["LAPLACE_CONNINFO"]="host=/tmp dbname=laplace user=laplace"
    with Snapshot() as db:
        result["database"] = db.rows("""SELECT json_build_array(current_database(),current_setting('server_version_num'),
            laplace_highway_fingerprint())""")[0]
        result["deployed"] = db.rows("""SELECT json_build_array(w.name, w.witness, w.trust, p.tier)
            FROM laplace_witnesses_named() w CROSS JOIN LATERAL laplace_physicalities(ARRAY[w.witness]) p
            WHERE w.name IN ('Universal Dependencies treebanks','Open Multilingual Wordnet','OpenSubtitles','Tatoeba',
            'Wiktextract','Wiktextract (kaikki.org)','ConceptNet','GeoNames','PropBank','Open English WordNet') ORDER BY w.name,w.witness""")
        result["aligned"] = db.rows("""SELECT json_build_array(l.label, count(DISTINCT a.claim))
            FROM (VALUES ('deprel'),('upos')) l(label)
            LEFT JOIN LATERAL (SELECT a.claim FROM laplace_containers(ARRAY[laplace_id(l.label)],'{}'::smallint[]) p
            JOIN public.attestation a ON a.claim=p.entity AND a.games>0
            JOIN laplace_witnesses_named() w ON w.witness=a.witness AND w.name='Universal Dependencies treebanks'
            WHERE cardinality(laplace_parts(p.path))=3 AND (laplace_parts(p.path))[2]=laplace_id(l.label)) a ON true
            GROUP BY l.label ORDER BY l.label""")
        result["shared_senses"] = db.rows("""WITH senses AS MATERIALIZED (
 SELECT p.entity,laplace_parts(p.path) AS k FROM laplace_containers(ARRAY[laplace_id('i46593')],'{}'::smallint[]) p
 WHERE laplace_path_length(p.path)=3 AND (laplace_parts(p.path))[3]=laplace_id('i46593')
), seen AS (
 SELECT DISTINCT s.entity, laplace_text(s.k[1]) form, laplace_text(s.k[2]) tag, a.witness
 FROM senses s CROSS JOIN LATERAL laplace_containers(ARRAY[s.entity,laplace_id('lexical sense')],'{}'::smallint[]) c
 JOIN public.attestation a ON a.claim=c.entity AND a.games>0
 WHERE laplace_parts(c.path)=ARRAY[s.k[1],laplace_id('lexical sense'),s.entity])
 SELECT json_build_array(entity,form,tag,witness) FROM seen ORDER BY tag,form,entity,witness""")
    result["release"]=revision
    print(json.dumps(result,indent=2))


if __name__=="__main__":
    if sys.argv[1:]==["--worker"]:
        probe()
    else:
        sys.path.insert(0,str(OPS/"installation"))
        from linux_job import execute, package
        from installed_parity import linux_files
        script="acceptance/ud_probes.py"
        files=[script,"acceptance/corpus_plan.py","acceptance/workspace_integrity.py", *linux_files("hart-server")]
        sys.exit(execute("hart-server",package("Laplace-Operations",OPS,files),
                         ["python3","-B",script,"--worker"],capture=False).returncode)
