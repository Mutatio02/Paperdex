import re


def title_match_rank(query: str, title: str) -> int:
    """Rank direct title matches independently of provider ranking."""
    words = re.findall(r"[^\W_]+", query.casefold())
    title_words = re.findall(r"[^\W_]+", title.casefold())
    if not words or not title_words:
        return 0
    compact = "".join(words)
    if compact == "".join(title_words):
        return 5
    if any("".join(title_words[:end]) == compact for end in range(1, min(len(title_words), len(compact)) + 1)):
        return 4
    if any(title_words[index:index + len(words)] == words for index in range(len(title_words))):
        return 3
    if len(words) > 1 and set(words).issubset(title_words):
        return 2
    if len(compact) >= 3 and any(
        title_words[index:index + len(words) - 1] == words[:-1]
        and title_words[index + len(words) - 1].startswith(words[-1])
        for index in range(len(title_words) - len(words) + 1)
    ):
        return 1
    return 0
