"""Compare witnessed math environment roles with an independently pinned manuscript."""
from collections import Counter
import json
import re


# These are the display forms used by the pinned paper, including nested
# expressions. They are verification inputs, never instructions to the reader.
DISPLAYS = ("equation", "equation*", "align", "align*", "alignat", "multline*",
            "array", "aligned", "cases", "pmatrix")


def verify_displays(read, raw, witness):
    paper = raw.decode("utf8")
    # Count the original starts separately from the captured text. A missing
    # close or a repeated, nested delimiter must not silently lower coverage.
    wanted = Counter()
    for kind in DISPLAYS:
        start, stop = "\\begin{" + kind + "}", "\\end{" + kind + "}"
        matches = re.findall(re.escape(start) + r".*?" + re.escape(stop), paper, re.S)
        if not matches or len(matches) != paper.count(start) or len(matches) != paper.count(stop):
            raise ValueError(f"Cannot establish complete reference spans for {kind}")
        wanted.update(matches)

    rows = read("""
        with roles as materialized (
            select p.entity, laplace_parts(p.path) as parts
            from physicality p
            where p.path @> array[laplace_text_id('formula')]
        ), evidence as (
            select distinct r.entity, r.parts[1] as subject, r.parts[3] as value,
                            a.games, a.tokens, c.matches
            from roles r
            join attestation a on a.claim=r.entity and a.witness=:'witness'::blake3 and a.games>0
            left join consensus c on c.claim=a.claim
            where cardinality(r.parts)=3 and r.parts[2]=laplace_text_id('formula')
        )
        select json_build_array(e.entity,e.subject,e.value,e.games,e.tokens,e.matches,laplace_text(e.value))
        from evidence e
        where exists (
            select 1 from physicality subj where subj.entity=e.subject
              and (laplace_parts(subj.path))[1]=laplace_text_id('math_environment')
        ) order by e.entity
    """, witness=witness)
    observed = Counter()
    links = []
    for row in rows:
        claim, subject, value, games, tokens, matches, text = json.loads(row)
        if not matches or not 0 < games <= tokens:
            raise ValueError(f"Missing testimony or standing for {claim}")
        observed[text] += tokens
        links.append(dict(claim=claim, subject=subject, value=value, matches=matches, tokens=tokens,
                          line=paper.count("\n", 0, paper.index(text)) + 1 if wanted[text] == 1 else None,
                          explore=f"/explore/entity/{subject}?lens=graph&reading=manuscript"))
    if wanted != observed:
        raise ValueError(f"Math environment mismatch, missing {sum((wanted - observed).values())}, "
                         f"unexpected {sum((observed - wanted).values())}")
    return dict(placements=sum(observed.values()), distinct_expressions=len(observed), evidence=links)
