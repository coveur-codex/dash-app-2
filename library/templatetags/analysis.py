from django import template

from library import omni

register = template.Library()


@register.simple_tag
def analysis_choices():
    return {"models": list(omni.MODELS), "prompts": omni.PROMPTS}


@register.filter
def timecode(ms):
    minutes, rest = divmod(ms, 60000)
    return f"{minutes:02}:{rest // 1000:02}.{rest % 1000:03}"


@register.filter
def seconds(ms):
    return f"{ms / 1000:.3f}"
