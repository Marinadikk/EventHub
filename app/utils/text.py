import re
import unicodedata


def slugify(value: str) -> str:
    """ASCII slug: lowercase, accents folded, non-alphanumerics → '-'."""
    normalized = unicodedata.normalize("NFKD", value).encode("ascii", "ignore").decode()
    slug = re.sub(r"[^a-z0-9]+", "-", normalized.lower()).strip("-")
    return slug or "category"
