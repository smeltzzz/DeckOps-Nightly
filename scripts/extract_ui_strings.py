"""Wrap direct user-facing Qt call literals with i18n.tr and update en.json.

This is a maintenance helper, not run at application startup. It only touches
known UI call sites and leaves commands, VDF keys, tokens and protocol values
alone. F-strings are wrapped for future placeholder-aware translation but are
not added as literal catalog keys because their runtime value is dynamic.
"""

import ast
import json
import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parents[1]
FILES = [ROOT / "src" / n for n in ("ui_install.py", "ui_manage.py", "ui_setup.py", "guide_text.py")]
EN = ROOT / "assets" / "locales" / "en.json"

FUNCS = {"_lbl", "_btn", "_desc", "_action", "add_action", "_note"}
METHODS = {
    "setText", "setWindowTitle", "setToolTip", "setAccessibleName",
    "setAccessibleDescription", "addButton", "setPlaceholderText", "setFormat",
}


def targets(tree):
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        name = node.func.id if isinstance(node.func, ast.Name) else (
            node.func.attr if isinstance(node.func, ast.Attribute) else "")
        if name == "append" and isinstance(node.func, ast.Attribute):
            # guide_text.py builds every displayed line with list.append.
            for arg in node.args:
                yield arg
            continue
        indices = []
        if name in FUNCS or name in METHODS:
            indices = [0]
        elif (name in ("warning", "information", "question", "critical")
              and isinstance(node.func, ast.Attribute)
              and isinstance(node.func.value, ast.Name)
              and node.func.value.id == "QMessageBox"):
            indices = [1, 2]
        for i in indices:
            if i < len(node.args):
                yield node.args[i]


def is_wrapped(text, start, end):
    before = text[max(0, start - 3):start]
    return before.endswith("tr(")


def main(write=True):
    catalog = json.loads(EN.read_text(encoding="utf-8"))
    added = 0
    for path in FILES:
        source = path.read_text(encoding="utf-8")
        tree = ast.parse(source)
        edits = []
        for node in targets(tree):
            if isinstance(node, ast.Constant) and isinstance(node.value, str):
                if not node.value:
                    continue
                start, end = node.col_offset, node.end_col_offset
                line_start = source.rfind("\n", 0, start) + 1
                abs_start = line_start + start
                abs_end = source.rfind("\n", 0, end) + 1 + end if "\n" in source[start:end] else line_start + end
                # AST columns are UTF-8 byte offsets; convert through the line.
                def pos(lineno, col):
                    lines = source.splitlines(keepends=True)
                    return sum(len(x) for x in lines[:lineno - 1]) + len(
                        lines[lineno - 1].encode("utf-8")[:col].decode("utf-8"))
                abs_start = pos(node.lineno, node.col_offset)
                abs_end = pos(node.end_lineno, node.end_col_offset)
                if is_wrapped(source, abs_start, abs_end):
                    continue
                literal = source[abs_start:abs_end]
                edits.append((abs_start, abs_end, f"tr({literal})"))
                if node.value not in catalog:
                    catalog[node.value] = node.value
                    added += 1
            elif isinstance(node, ast.JoinedStr):
                def pos(lineno, col):
                    lines = source.splitlines(keepends=True)
                    return sum(len(x) for x in lines[:lineno - 1]) + len(
                        lines[lineno - 1].encode("utf-8")[:col].decode("utf-8"))
                abs_start = pos(node.lineno, node.col_offset)
                abs_end = pos(node.end_lineno, node.end_col_offset)
                if is_wrapped(source, abs_start, abs_end):
                    continue
                literal = source[abs_start:abs_end]
                edits.append((abs_start, abs_end, f"tr({literal})"))
        if edits:
            out = source
            for start, end, replacement in sorted(edits, reverse=True):
                out = out[:start] + replacement + out[end:]
            if "from i18n import tr" not in out:
                lines = out.splitlines(keepends=True)
                # after __future__ imports if present, else after module docstring
                idx = 0
                try:
                    mod = ast.parse(out)
                    body = mod.body
                    idx = 1 if body and isinstance(body[0], ast.Expr) and isinstance(
                        getattr(body[0], "value", None), ast.Constant) and isinstance(body[0].value.value, str) else 0
                    while idx < len(body) and isinstance(body[idx], ast.ImportFrom) and body[idx].module == "__future__":
                        idx += 1
                    insert_line = body[idx - 1].end_lineno if idx > 0 else 0
                except Exception:
                    insert_line = 0
                lines.insert(insert_line, "from i18n import tr\n")
                out = "".join(lines)
            if write:
                path.write_text(out, encoding="utf-8", newline="\n")
        print(f"{path.name}: {len(edits)} call literals wrapped")
    EN.write_text(json.dumps(catalog, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(f"catalog: {added} new strings, {len(catalog)} total")


if __name__ == "__main__":
    main("--check" not in sys.argv)
