"""How the narration sounds: the parts of SYSTEM/NARRATION_STYLE.md that a machine can count.

Every finding is a WARN. Style is the writer's judgement and never blocks a film. The limits are the studio's own."""
import re

SHORT = 6           # words in a sentence that lands
RUN = 6             # sentences in a row that may not all be the same length
SPREAD = 3          # longest minus shortest, in words, for a run to count as the same length
SAME_START = 4      # sentences in a row that may not start with the same word
SAMPLE = 40         # sentences needed before the averages mean anything
AVERAGE = 18        # words per sentence, across the film
FEW_SHORT = .08     # share of short sentences below which nothing lands
OPENING = 20        # words the first sentence may have
WORDS_PER_QUESTION = 150

STOCK = ("little did they know", "little did he know", "little did she know", "in a world where", "buckle up",
         "but here's the thing", "what happened next will", "you won't believe", "changed everything",
         "changed the world forever", "let that sink in", "tapestry", "delve into", "shocked the world",
         "the rest is history", "a testament to", "stark reminder", "shrouded in mystery", "one thing is certain",
         "only time will tell", "what if i told you", "nothing could have prepared", "could not be higher",
         "couldn't be higher", "sent shockwaves", "web of lies", "it's important to note", "it is important to note",
         "stranger than fiction", "but that's not all", "a story of greed", "stood the test of time")
_SLOW = re.compile(r"(?:in this (?:documentary|video|film|episode)|welcome\b|hello\b|today,? (?:we|i)\b|"
                   r"(?:throughout|for most of) (?:human )?history|since the (?:dawn|beginning) of|"
                   r"from the (?:dawn|beginning) of|for (?:centuries|millennia|as long as)|have you ever|"
                   r"in today's|we all know|when (?:you|we|people) think (?:of|about))", re.I)
_NOT_JUST = re.compile(r"\b(?:not|\w+n't) (?:just|only|merely|simply)\b", re.I)
_MIND = re.compile(r"\b(?:he|she|they) (?:\w+ly )?(?:feels?|felt|fears?|feared|knows?|knew|reali[sz]e[sd]?|hopes?|hoped|"
                   r"wonders?|wondered|wants?|wanted|thinks?|thought)\b", re.I)
_QUOTED = re.compile(r"[\"\u201c][^\"\u201c\u201d]*[\"\u201d]")


def straight(text):
    return text.replace("\u2019", "'")


def own_words(text):
    """The sentence without what it quotes: a source may use a stock phrase, the narrator may not."""
    return _QUOTED.sub(" ", straight(text))


def stock_phrases(text):
    low = own_words(text).casefold()
    return [s for s in STOCK if s in low]


def _runs(rows, least, joins):
    """Stretches of at least `least` rows that belong together, never across a section. They do not overlap."""
    i = 0
    while i + least <= len(rows):
        j = i + 1
        while j < len(rows) and rows[j]["section"] == rows[i]["section"] and joins(rows[i:j + 1]):
            j += 1
        if j - i >= least and joins(rows[i:j]):
            yield rows[i:j]
            i = j
        else:
            i += 1


def check(sentences):
    """Issues in the same form as lint: {level, code, message, sentence_id}."""
    out = []

    def flag(code, msg, sid=None):
        out.append({"level": "WARN", "code": code, "message": msg, "sentence_id": sid})

    rows = [{"id": s["id"], "section": s["section"], "text": s["text"], "claims": s["claim_ids"],
             "n": len(s["text"].split()), "own": own_words(s["text"])} for s in sentences]
    if not rows:
        return out
    first = rows[0]
    if _SLOW.match(first["own"].strip()):
        flag("SLOW_OPENING", "Opens by clearing its throat. Start with a person, place or object and what is happening",
             first["id"])
    elif first["n"] > OPENING:
        flag("SLOW_OPENING", f"The first sentence has {first['n']} words. Open with a short one", first["id"])

    def level(run):
        n = [r["n"] for r in run]
        return min(n) > SHORT and max(n) - min(n) <= SPREAD

    for run in _runs(rows, RUN, level):
        flag("FLAT_RHYTHM", f"{len(run)} sentences in a row are about as long as each other. Break them up with a short "
             "one", run[0]["id"])

    def word(r):
        m = re.search(r"\w+", r["text"])
        return m and m.group().casefold()

    for run in _runs(rows, SAME_START, lambda run: len({word(r) for r in run}) == 1):
        flag("SAME_START", f"{len(run)} sentences in a row start with \"{word(run[0])}\"", run[0]["id"])

    asks = [r for r in rows if r["own"].rstrip().endswith("?")]
    for run in _runs(rows, 3, lambda run: all(r in asks for r in run)):
        flag("QUESTIONS_STACKED", f"{len(run)} questions in a row. Keep the one the viewer is asking", run[0]["id"])
    words = sum(r["n"] for r in rows)
    if len(asks) >= 5 and words < len(asks) * WORDS_PER_QUESTION:
        flag("MANY_QUESTIONS", f"{len(asks)} questions in {words} words. Turn most of them into statements")
    for r in rows:
        if not r["claims"] and _MIND.search(r["own"]):
            flag("MIND_READING", "Says what someone felt, wanted or knew, but cites no claim. Show what they did, or cite "
                 "the source that records it", r["id"])
    twists = [r for r in rows if _NOT_JUST.search(r["own"])]
    if len(twists) >= 3:
        flag("REPEATED_TURN", f"\"Not just X, but Y\" is used {len(twists)} times. Say what it is", twists[2]["id"])
    if len(rows) >= SAMPLE:
        mean = words / len(rows)
        if mean > AVERAGE:
            flag("HEAVY_SENTENCES", f"Sentences average {mean:.0f} words. Aim for 8 to 18 in most of them")
        short = sum(r["n"] <= SHORT for r in rows)
        if short < len(rows) * FEW_SHORT:
            flag("FEW_SHORT_LINES", f"Only {short} of {len(rows)} sentences have {SHORT} words or fewer, so nothing lands")
    return out
