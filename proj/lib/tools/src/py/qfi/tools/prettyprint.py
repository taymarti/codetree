from dataclasses import is_dataclass, fields as dc_fields
from typing import Any
from pydantic import BaseModel

COLORS = [
    "\033[91m", "\033[92m", "\033[93m",
    "\033[94m", "\033[95m", "\033[96m"
]
RESET = "\033[0m"

def pretty_print(obj: Any, level: int = 0) -> str:
    lines = []

    def indent(n): return "    " * n
    def color(n): return COLORS[n % len(COLORS)]
    def comma(i, total): return "," if i < total - 1 else ""
    def closing_char(obj): return "]" if isinstance(obj, list) else ")" if isinstance(obj, tuple) else "}"

    def is_model(obj): return isinstance(obj, BaseModel)

    def get_fields(obj):
        if is_dataclass(obj):
            return [(f.name, getattr(obj, f.name)) for f in dc_fields(obj)]
        elif is_model(obj):
            return list(obj.model_fields.items()) if hasattr(obj, "model_fields") else list(obj.__fields__.items())
        return []

    def get_value(obj, key):
        return getattr(obj, key) if is_dataclass(obj) else obj.__dict__.get(key)

    def render_value(value, indent_level, index, total):
        if is_dataclass(value) or is_model(value):
            lines.append(f"{color(indent_level)}{value.__class__.__name__}({RESET}")
            fields = get_fields(value)
            for i, (name, _) in enumerate(fields):
                val = get_value(value, name)
                lines.append(f"{indent(indent_level + 1)}{color(indent_level + 1)}{name}{RESET} = " + render_container_or_scalar(val, indent_level + 1, i, len(fields)))
            lines.append(f"{indent(indent_level)}{color(indent_level)}){RESET}{comma(index, total)}")
            return ""
        elif isinstance(value, (list, tuple, dict)):
            return render_container_or_scalar(value, indent_level, index, total)
        else:
            return f"{color(indent_level)}{repr(value)}{RESET}{comma(index, total)}"

    def render_container_or_scalar(value, indent_level, index, total):
        if isinstance(value, dict):
            lines.append(f"{color(indent_level)}{{{RESET}")
            items = list(value.items())
            for i, (k, v) in enumerate(items):
                line = f"{indent(indent_level + 1)}{color(indent_level + 1)}{repr(k)}{RESET}: "
                if is_dataclass(v) or is_model(v) or isinstance(v, (list, tuple, dict)):
                    lines.append(line)
                    render_container_or_scalar(v, indent_level + 2, i, len(items))
                else:
                    line += f"{color(indent_level + 1)}{repr(v)}{RESET}{comma(i, len(items))}"
                    lines.append(line)
            lines.append(f"{indent(indent_level)}{color(indent_level)}}}{RESET}{comma(index, total)}")
            return ""
        elif isinstance(value, (list, tuple)):
            open_char = "[" if isinstance(value, list) else "("
            close_char = "]" if isinstance(value, list) else ")"
            lines.append(f"{color(indent_level)}{open_char}{RESET}")
            for i, item in enumerate(value):
                lines.append(f"{indent(indent_level + 1)}" + render_value(item, indent_level + 2, i, len(value)))
            lines.append(f"{indent(indent_level)}{color(indent_level)}{close_char}{RESET}{comma(index, total)}")
            return ""
        elif is_dataclass(value) or is_model(value):
            render_value(value, indent_level, index, total)
            return ""
        else:
            return f"{color(indent_level)}{repr(value)}{RESET}{comma(index, total)}"

    if is_dataclass(obj) or is_model(obj):
        lines.append(f"{color(level)}{obj.__class__.__name__}({RESET}")
        fields = get_fields(obj)
        for i, (name, _) in enumerate(fields):
            if not _.repr:
                continue
            val = get_value(obj, name)
            lines.append(f"{indent(level + 1)}{color(level + 1)}{name}{RESET} = " + render_container_or_scalar(val, level + 1, i, len(fields)))
        lines.append(f"{color(level)}){RESET}")
    else:
        lines.append(render_value(obj, level, 0, 1))

    return "\n".join(lines)