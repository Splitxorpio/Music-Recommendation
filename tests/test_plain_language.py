"""Nothing technical reaches the screen. Every string the pages can show (stage text, live notes, counters'
labels, error messages) is collected from the source and checked against a list of technical words."""
import ast
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SHOWN_BY_CALL = {"SourceError", "AuthError", "HTTPException", "fact", "progress", "tick"}   # calls whose text a person reads
SHOWN_KEYWORDS = {"now", "label"}                                                        # P.tick(..., now=, label=)
TECHNICAL = ["musicbrainz", "deezer", "itunes", "reccobeats", "calibrat", "unvalidated", "clip", "api key", "api_key", "token",
             "csrf", "operator", "development mode", "json", "isrc", "cluster", "queue", "database", "cache", "server", "lastfm_",
             "http", "worker", "lease", "k-means", "sub-taste", "error 4", "error 5"]
ALLOWED_CONTEXT = [                                  # words that are fine in this exact phrase
]


def text_of(node) -> str:
    """The words a person would read: literal text, and the literal parts of f-strings and + joins. Names, keys
    and calls inside an f-string's {braces} are values, not wording, so they're skipped."""
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.JoinedStr):
        return "".join(v.value if isinstance(v, ast.Constant) else " " for v in node.values)
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        return text_of(node.left) + text_of(node.right)
    return ""


def shown_strings(path: Path):
    tree = ast.parse(path.read_text())
    for n in ast.walk(tree):
        if not isinstance(n, ast.Call):
            continue
        name = n.func.attr if isinstance(n.func, ast.Attribute) else getattr(n.func, "id", "")
        if name in SHOWN_BY_CALL:
            args = n.args[1:] if name == "HTTPException" else n.args       # HTTPException(status, message)
            for a in args:
                yield n.lineno, from_arg(a)
        for kw in n.keywords:
            if kw.arg in SHOWN_KEYWORDS and name in SHOWN_BY_CALL | {"stage"}:
                yield n.lineno, from_arg(kw.value)


def from_arg(a):
    return text_of(a)


def candidates():
    files = [p for p in (ROOT / "frequency").rglob("*.py") if "migrations" not in p.parts]
    files += [ROOT / n for n in ("candidates.py", "artist_genres.py", "enrich_audio.py", "calibrate.py", "taste_profile.py",
                                 "check_coverage.py", "artwork.py", "pipeline.py")]
    return files


def test_no_technical_words_in_anything_shown_to_people():
    offenders = []
    for path in candidates():
        for line, text in shown_strings(path):
            low = text.lower()
            for w in TECHNICAL:
                if re.search(r"(?<![a-z])" + re.escape(w), low):
                    offenders.append(f"{path.relative_to(ROOT)}:{line}  '{w}' in  {text.strip()[:110]!r}")
    assert not offenders, "technical wording on screen:\n" + "\n".join(offenders)


def test_stage_text_is_plain():
    import progress
    offenders = []
    for s in progress.STAGES:
        text = " ".join([s["title"], *s["lines"], s["blurb"]]).lower()
        offenders += [f"{s['key']}: {w}" for w in TECHNICAL if re.search(r"(?<![a-z])" + re.escape(w), text)]
    assert not offenders, offenders


def test_named_message_constants_are_plain():
    from frequency.api.app import GENERIC_FAILURE
    from frequency.sources import lastfm, spotify
    texts = [GENERIC_FAILURE, spotify.DEV_MODE_MESSAGE, *spotify.TERM_WORDS.values(), *lastfm.PERIOD_WORDS.values()]
    bad = [(t, w) for t in texts for w in TECHNICAL if re.search(r"(?<![a-z])" + re.escape(w), t.lower())]
    assert not bad, bad
