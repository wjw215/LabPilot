"""Local keyword rewrite for the sparse branch only."""
import re
import unicodedata

# Keep boundaries between meaningful fragments so Chinese bigrams do not cross gaps.
_FILLER = re.compile(
    r"有没有|帮我|给我|我想要|我想|我需要|我希望|我要|想买|想找|推荐|一款|一个|"
    r"最好是|最好能|最好|希望能|请问|麻烦|要求是|要求|需要|可以|能够|预算|价格|"
    r"的|[，。！？、,!?；;：:]"
)
_PRICE = re.compile(r"(?<![a-z0-9.])\d+(?:\.\d+)?\s*(?:元|块钱)(?:以内|以下|左右)?")
_UNIT = re.compile(r"(\d+(?:\.\d+)?)\s*(毫米|厘米|千克|毫升|英寸|瓦特|伏特|安培|千瓦|吉赫兹)")
_UNITS = dict(毫米="mm", 厘米="cm", 千克="kg", 毫升="ml", 英寸="inch",
              瓦特="w", 伏特="v", 安培="a", 千瓦="kw", 吉赫兹="ghz")


def keywords(query: str) -> str:
    text = unicodedata.normalize("NFKC", query).casefold()
    fragments = _FILLER.sub(" ", _PRICE.sub(" ", text)).split()
    # Keep the original unit and model as well as common alternate spellings.
    fragments.extend(n + _UNITS[u] for n, u in _UNIT.findall(text))
    fragments.extend(re.findall(r"(?<![a-z0-9])(?:rtx|gtx|rx)(\d{3,4})(?!\d)", text))
    return " ".join(dict.fromkeys(fragments)) or query
