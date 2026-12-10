from pathlib import Path

from fastapi.templating import Jinja2Templates

templates = Jinja2Templates(directory=str(Path(__file__).parent / "templates"))

from app import overview  # noqa: E402

templates.env.globals["unread_alerts"] = overview.unread_alerts
templates.env.globals["stage_label"] = lambda key: overview.STAGE_LABELS.get(key, key)
templates.env.globals["nav_productions"] = overview.recent_productions


def _tagchips(text: str):
    """A performed line for the review page: the words as they are, each [speech tag] as a small chip."""
    from markupsafe import Markup, escape

    from app.text import TAG_RE

    out, last = [], 0
    for m in TAG_RE.finditer(text or ""):
        out.append(str(escape(text[last:m.start()])))
        out.append(f'<span class="chip tag">{escape(m.group(1))}</span>')
        last = m.end()
    out.append(str(escape((text or "")[last:])))
    return Markup("".join(out))


templates.env.filters["tagchips"] = _tagchips
