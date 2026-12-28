import codecs
import re
import unicodedata

ANYWHERE = (
    "(?<!f)a+v+t{2,}(?:n+(?!eq)|r+e|h+u|y+r+g)",
    "sntt+[bvr]+g",
    "jrgonpx",
    "enturnq",
    "gbjryurnq",
    "wvtnobb",
)
WHOLE_WORDS = (
    "sntf?",
    "xvxrf?",
    "puvaxf?",
    "fcv(?:p|px)f?",
    "tbbxf?",
    "genaa(?:l|vrf)",
    "cnxvf?",
    "ergneq(?:f|rq)?",
    "ornaref?",
    "xnssvef?",
)
PATTERN = re.compile(codecs.decode("|".join(ANYWHERE), "rot13"))
WORD = re.compile(codecs.decode("|".join(WHOLE_WORDS), "rot13"))
SWAPS = str.maketrans("013456789@$!|", "oieasgtbgasii")
LOOKALIKES = str.maketrans("\u0430\u0435\u043e\u0440\u0441\u0445\u0456\u0455\u043a\u03b1\u03b5\u03b9\u03bf\u03ba"
                           "\u0274\u026a\u0262\u1d00\u0280\u1d07\u1d0b\ua730\u1d1b\u1d0f\ua731\u1d18\u1d04\u029c",
                           "aeopcxiskaeiok" "nigarekftospch")
LOOKALIKES.update({start + n: chr(97 + n) for start in (0x1F1E6, 0x1F150, 0x1F170) for n in range(26)})


def has_slur(text):
    plain = "".join(c for c in unicodedata.normalize("NFKD", (text or "").translate(LOOKALIKES)).casefold()
                    if not unicodedata.combining(c)).translate(LOOKALIKES)
    for version in (plain, plain.translate(SWAPS)):
        words = ["".join(c for c in token if c.isalnum()) for token in version.split()]
        words += "".join(word if len(word) == 1 else " " for word in words).split()
        for word in words:
            word = re.sub(r"\d", "", word)
            if PATTERN.search(word) or WORD.fullmatch(word) or WORD.fullmatch(re.sub(r"(.)\1{2,}", r"\1", word)):
                return True
    return False
