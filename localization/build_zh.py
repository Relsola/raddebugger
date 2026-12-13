"""Build the Windows zh-CN edition from a clean RAD Debugger Git revision."""

import argparse
from dataclasses import dataclass, field
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile


HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
RAD_META = Path("src/raddbg/raddbg.mdesk")
DEBUG_META = Path("src/dbg_engine/dbg_engine.mdesk")
RAD_CORE = Path("src/raddbg/raddbg_core.c")
RAD_WIDGETS = Path("src/raddbg/raddbg_widgets.c")
RAD_WIDGETS_HEADER = Path("src/raddbg/raddbg_widgets.h")
# Metadesk symbol, upstream font filename, generated filename, and bundled font.
FONT_OVERRIDES = (
    ("rd_default_main_font_bytes", "segoeui.ttf", "raddbg-zh-cn.ttf", "Rad UI SC.ttf"),
    ("rd_default_code_font_bytes", "JetBrainsMono-Regular.ttf", "raddbg-zh-cn-code.ttf", "Rad Code SC.ttf"),
)
FONT_LICENSE = HERE / "font" / "OFL.txt"

QUOTED = r"""(?:"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*')"""
TOKEN = re.compile(QUOTED + r"|`[^`]*`|[^\s\"'`]+")
TABLE_ROW = re.compile(r"^[ \t]*\{(?P<fields>[^\n]*?)\}[ \t]*(?://[^\n]*)?$", re.M)
SCHEMA_MARKER = re.compile(r"^[ \t]*//- rjf: @schema (\w+)\b[^\n]*$", re.M)
TAG = r"@\w+(?:\((?:" + QUOTED + r"""|[^)'"\n])*\))?"""
SCHEMA_FIELD = re.compile(
    rf"^[ \t]*(?:{TAG}[ \t]*)*(?P<key>'\w+'|\w+)[ \t]*:", re.M
)
SCHEMA_LABEL = re.compile(rf"@(?P<tag>display_name|description)\((?P<value>{QUOTED})\)")
MENU = re.compile(
    r"^(?P<indent>[ \t]+)String8 name;\n(?=[ \t]+U32 codepoint;)"
    r"(?P<fields>[\s\S]*?^[ \t]+items\[\] =\n[ \t]+\{\n)"
    r"(?P<rows>[\s\S]*?)(?=^[ \t]+\};)",
    re.M,
)
MENU_ROW = re.compile(r'(\{\s*str8_lit\()("[^"]+")(\),[^\n]*_menu_key\})')
FORMAT_SPECIFIER = re.compile(r"%(?:%|[0-9.*+# -]*(?:I32|I64|ll|hh|l|h|z|t)?[A-Za-z])")

TABLES = (
    (DEBUG_META, "D_CmdTable", "string", "debug_commands", "command"),
    (RAD_META, "RD_CmdTable", "string", "commands", "command"),
    (RAD_META, "RD_WatchTabFastPathTable", "name_lower", "watch_tabs", "tab"),
    (RAD_META, "RD_ViewTabFastPathTable", "name_lower", "view_tabs", "tab"),
    (RAD_META, "RD_VocabTable", "code_name", "labels", "vocabulary"),
)


@dataclass
class Report:
    translated: int = 0
    stale: list[str] = field(default_factory=list)

    def translate(self, key, original, pair):
        expected, translated = pair
        if original != expected:
            self.stale.append(f"{key}: expected {expected!r}, upstream has {original!r}")
            return None
        self.translated += 1
        return translated

    def missing(self, prefix, entries, seen):
        self.stale.extend(f"{prefix}.{key}: missing upstream" for key in entries if key not in seen)


def c_string(value):
    return json.dumps(value, ensure_ascii=False)


def unquoted(value):
    return value[1:-1] if value.startswith(('"', "'")) else value


def replace_spans(text, edits):
    for start, end, replacement in sorted(edits, reverse=True):
        text = text[:start] + replacement + text[end:]
    return text


def unique(matches, label):
    matches = list(matches)
    if len(matches) != 1:
        raise ValueError(f"{label}: expected one source location, found {len(matches)}")
    return matches[0]


def replace_exact(text, old, new, label, count=1):
    found = text.count(old)
    if found != count:
        raise ValueError(f"{label}: expected {count} source location(s), found {found}")
    return text.replace(old, new)


def find_table(text, name):
    table = re.compile(
        r"^@table\((?P<columns>[^\n)]*)\)[ \t]*\n(?:[ \t]*//[^\n]*\n)*"
        + re.escape(name)
        + r":[^\n]*\n(?:[ \t]*//[^\n]*\n)*\{\n(?P<rows>[\s\S]*?)^\}",
        re.M,
    )
    return unique(table.finditer(text), name)


def table_rows(table, label):
    columns = table["columns"].split()
    for row in TABLE_ROW.finditer(table["rows"]):
        fields = list(TOKEN.finditer(row["fields"]))
        if len(fields) != len(columns):
            raise ValueError(f"{label}: table row no longer matches its columns: {row[0][:90]}")
        yield row, dict(zip(columns, fields, strict=True))


def translate_table(text, table_name, key_field, entries, kind, tab_description, report):
    table = find_table(text, table_name)
    rows = table["rows"]
    edits = []
    seen = set()
    for row, fields in table_rows(table, table_name):
        key = unquoted(fields[key_field][0])
        original_name = unquoted(fields["display_name"][0])
        translated_name = None
        row_edits = []
        if key in entries:
            if key in seen:
                raise ValueError(f"{table_name}.{key}: ambiguous command or label ID")
            seen.add(key)
            entry = entries[key]
            translated_name = report.translate(f"{table_name}.{key}", original_name, entry["name"])
            if translated_name is not None:
                span = fields["display_name"].span()
                row_edits.append((*span, c_string(translated_name)))
                if kind == "command":
                    aliases = fields["search_tags"]
                    old_tags = unquoted(aliases[0])
                    search_terms = [term for term in (old_tags, original_name) if term]
                    row_edits.append((*aliases.span(), c_string(", ".join(search_terms))))
                if kind == "vocabulary":
                    plural = fields["display_name_plural"]
                    if unquoted(plural[0]):
                        row_edits.append((*plural.span(), c_string(entry.get("plural", translated_name))))
            if "description" in entry:
                field_name = "desc" if kind == "command" else "description"
                desc = fields[field_name]
                translated = report.translate(
                    f"{table_name}.{key}.description", unquoted(desc[0]), entry["description"]
                )
                if translated is not None:
                    row_edits.append((*desc.span(), c_string(translated)))
        replacement = replace_spans(row["fields"], row_edits)
        if kind == "tab":
            description = tab_description["zh" if translated_name else "en"].format(
                name=translated_name or original_name
            )
            alias = original_name if translated_name else ""
            replacement = f'{replacement.rstrip()}  {c_string(description)}  {c_string(alias)}  '
        if replacement != row["fields"]:
            edits.append((*row.span("fields"), replacement))

    report.missing(table_name, entries, seen)
    replacements = [(*table.span("rows"), replace_spans(rows, edits))]
    if kind == "tab":
        columns = table["columns"] + "   open_tab_desc   open_tab_alias"
        replacements.append((*table.span("columns"), columns))
    return replace_spans(text, replacements)


def translate_settings(text, catalog, report):
    markers = list(SCHEMA_MARKER.finditer(text))
    by_name = {marker[1]: marker for marker in markers}
    edits = []
    for schema, entries in catalog.items():
        marker = by_name.get(schema)
        if marker is None:
            report.missing(schema, entries, set())
            continue
        index = markers.index(marker)
        end = markers[index + 1].start() if index + 1 < len(markers) else len(text)
        block = text[marker.end():end]
        seen = set()
        for match in SCHEMA_FIELD.finditer(block):
            key = unquoted(match["key"])
            if key not in entries:
                continue
            if key in seen:
                raise ValueError(f"{schema}.{key}: ambiguous setting ID")
            seen.add(key)
            start = match.start()
            while start > 0:
                line_start = block.rfind("\n", 0, start - 1) + 1
                line = block[line_start:start]
                if not line.lstrip().startswith("@") or SCHEMA_FIELD.match(line):
                    break
                start = line_start
            label_source = block[start:match.start("key")]
            labels = {label["tag"]: label for label in SCHEMA_LABEL.finditer(label_source)}
            for part, pair in entries[key].items():
                tag = "display_name" if part == "name" else part
                location = f"{schema}.{key}.{part}"
                if tag not in labels:
                    report.stale.append(f"{location}: missing upstream label")
                    continue
                label = labels[tag]
                translated = report.translate(location, unquoted(label["value"]), pair)
                if translated is not None:
                    left, right = label.span("value")
                    offset = marker.end() + start
                    edits.append((offset + left, offset + right, c_string(translated)))
        report.missing(schema, entries, seen)
    return replace_spans(text, edits)


def translate_menu(sources, entries, report):
    text = sources[RAD_CORE]
    menu = unique(MENU.finditer(text), "main menu layout")
    rows = menu["rows"]
    seen = set()

    def add_label(match):
        original = unquoted(match[2])
        translated = original
        if original in entries:
            translated = report.translate(f"menu.{original}", original, entries[original]) or original
            seen.add(original)
        return f"{match[1]}{match[2]}), str8_lit({c_string(translated)}{match[3]}"

    rows, count = MENU_ROW.subn(add_label, rows)
    if count != len(re.findall(r"^[ \t]*\{", menu["rows"], re.M)) or count == 0:
        raise ValueError("main menu layout: unexpected row structure")
    report.missing("menu", entries, seen)
    start, end = menu.span("rows")
    text = replace_spans(text, [(start, end, rows)])
    new_field = f'{menu["indent"]}String8 name;\n{menu["indent"]}String8 display_name;\n'
    text = text[:menu.start()] + new_field + text[menu.start("fields"):]
    sources[RAD_CORE] = replace_exact(
        text, "rd_menu_bar_button(items[idx].name)",
        "rd_menu_bar_button(items[idx].name, items[idx].display_name)", "main menu label",
    )
    for path in (RAD_WIDGETS, RAD_WIDGETS_HEADER):
        sources[path] = replace_exact(
            sources[path], "rd_menu_bar_button(String8 string)",
            "rd_menu_bar_button(String8 string, String8 display_string)", "main menu button signature",
        )
    flags = "UI_BoxFlag_DrawText|UI_BoxFlag_DrawBorder|UI_BoxFlag_DrawBackground|UI_BoxFlag_Clickable|UI_BoxFlag_DrawHotEffects"
    sources[RAD_WIDGETS] = replace_exact(
        sources[RAD_WIDGETS],
        f"  UI_Box *box = ui_build_box_from_string({flags}, string);",
        "  UI_Key key = ui_key_from_string(ui_active_seed_key(), string);\n"
        f"  UI_Box *box = ui_build_box_from_key({flags}, key);\n"
        "  ui_box_equip_display_string(box, display_string);",
        "main menu button display and key",
    )


def translate_inline(text, entries, report):
    for key, entry in entries.items():
        original, translation = entry["name"]
        if FORMAT_SPECIFIER.findall(original) != FORMAT_SPECIFIER.findall(translation):
            raise ValueError(f"{key}: translation changes C format specifiers")
        anchor = entry["anchor"]
        if anchor.count("{text}") != 1:
            raise ValueError(f"{key}: expected one {{text}} placeholder in anchor")
        before = anchor.replace("{text}", c_string(original))
        if text.count(before) != 1:
            report.stale.append(f"{key}: missing or ambiguous UI display literal")
            continue
        text = text.replace(before, anchor.replace("{text}", c_string(translation)), 1)
        report.translated += 1
    return text


def translate_icon_buttons(sources, buttons, report):
    original_signature = "rd_icon_button(RD_IconKind kind, FuzzyMatchRangeList *matches, String8 string)"
    explicit_signature = (
        "rd_icon_button_with_label(RD_IconKind kind, FuzzyMatchRangeList *matches, "
        "String8 string, String8 display_string)"
    )
    widgets = sources[RAD_WIDGETS]
    implementation = f"{original_signature}\n{{\n  String8 display_string = ui_display_part_from_key_string(string);"
    wrapper = (
        f"{original_signature}\n{{\n"
        "  return rd_icon_button_with_label(kind, matches, string, ui_display_part_from_key_string(string));\n"
        f"}}\n\ninternal UI_Signal\n{explicit_signature}\n{{"
    )
    sources[RAD_WIDGETS] = replace_exact(widgets, implementation, wrapper, "icon button display and key")
    prototype = f"internal UI_Signal {original_signature};"
    sources[RAD_WIDGETS_HEADER] = replace_exact(
        sources[RAD_WIDGETS_HEADER], prototype, f"{prototype}\ninternal UI_Signal {explicit_signature};",
        "icon button declaration",
    )
    text = sources[RAD_CORE]
    for key, entry in buttons.items():
        original, translation = entry["name"]
        icon = entry["icon"]
        before = f"rd_icon_buttonf({icon}, 0, {c_string(original)})"
        if text.count(before) != 1:
            report.stale.append(f"{key}: missing or ambiguous icon button")
            continue
        localized = (
            f"rd_icon_button_with_label({icon}, 0, str8_lit({c_string(original)}), "
            f"str8_lit({c_string(translation)}))"
        )
        text = text.replace(before, localized, 1)
        report.translated += 1
    sources[RAD_CORE] = text


def unique_json_keys(pairs):
    entries = {}
    for key, value in pairs:
        if key in entries:
            raise ValueError(f"duplicate translation catalog key: {key}")
        entries[key] = value
    return entries


def apply_localization(worktree, catalog):
    report = Report()
    source_paths = {RAD_META, DEBUG_META, RAD_CORE, RAD_WIDGETS, RAD_WIDGETS_HEADER}
    source_paths.update(Path(key) for key in catalog["inline"])
    files = {path: (worktree / path).resolve() for path in source_paths}
    if any(not file.is_relative_to(worktree.resolve()) for file in files.values()):
        raise ValueError("translation target is outside the temporary worktree")
    sources = {path: file.read_text(encoding="utf-8") for path, file in files.items()}
    for path, table, key, section, kind in TABLES:
        sources[path] = translate_table(
            sources[path], table, key, catalog[section], kind, catalog["open_tab_description"], report
        )
    rad_meta = translate_settings(sources[RAD_META], catalog["settings"], report)
    rad_meta = replace_exact(
        rad_meta,
        'str8_lit_comp("Opens a $(a.display_name) tab."), {0}',
        'str8_lit_comp("$(a.open_tab_desc)"), str8_lit_comp("$(a.open_tab_alias)")',
        "open-tab descriptions and aliases",
        count=2,
    )
    for symbol, upstream, generated, _ in FONT_OVERRIDES:
        rad_meta = replace_exact(
            rad_meta,
            f'@embed_file {symbol}: "../data/{upstream}"',
            f'@embed_file {symbol}: "../data/{generated}"',
            f"embedded font {symbol}",
        )
    sources[RAD_META] = rad_meta
    translate_menu(sources, catalog["menus"], report)
    translate_icon_buttons(sources, catalog["icon_buttons"], report)
    for path, entries in catalog["inline"].items():
        sources[Path(path)] = translate_inline(sources[Path(path)], entries, report)
    for path, text in sources.items():
        files[path].write_text(text, encoding="utf-8", newline="\n")
    return report, sorted(file.relative_to(worktree.resolve()) for file in files.values())


def git(*args, capture=False, env=None):
    return subprocess.run(
        ["git", "-C", str(ROOT), *map(str, args)],
        capture_output=capture, text=True, check=True, env=env,
    ).stdout


def vc_environment():
    env = os.environ.copy()
    env["CL"] = f'{env.get("CL", "")} /utf-8'.strip()
    if not (shutil.which("cl.exe") and env.get("VSCMD_ARG_TGT_ARCH") == "x64"):
        program_files = env.get("PROGRAMFILES(X86)") or env["PROGRAMFILES"]
        vswhere = Path(program_files) / "Microsoft Visual Studio/Installer/vswhere.exe"
        devcmd = next(iter(subprocess.check_output(
            [vswhere, "-latest", "-products", "*", "-requires", "Microsoft.VisualStudio.Component.VC.Tools.x86.x64",
             "-find", r"Common7\Tools\VsDevCmd.bat"],
            text=True,
        ).splitlines()), "")
        if not devcmd:
            raise ValueError("Visual Studio x64 C/C++ build tools were not found")
        env["RADDBG_ZH_VSDEVCMD"] = devcmd
    else:
        env.pop("RADDBG_ZH_VSDEVCMD", None)
    return env


def build(worktree, output):
    for _, _, generated, bundled in FONT_OVERRIDES:
        shutil.copyfile(HERE / "font" / bundled, worktree / "data" / generated)
    wrapper = worktree / "localize-build.cmd"
    wrapper.write_text(
        '@echo off\nsetlocal\n'
        'if not defined RADDBG_ZH_VSDEVCMD goto build\n'
        'call "%RADDBG_ZH_VSDEVCMD%" -no_logo -arch=x64 -host_arch=x64\n'
        'if errorlevel 1 exit /b 1\n'
        ':build\n'
        'call build.bat raddbg release\n'
        'exit /b %errorlevel%\n',
        encoding="ascii",
    )
    subprocess.run(["cmd.exe", "/d", "/c", wrapper.name], cwd=worktree, env=vc_environment(), check=True)
    output.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".radzh-", dir=output) as staging:
        staging = Path(staging)
        files = {
            "raddbg.exe": worktree / "build/raddbg.exe",
            "LICENSE.txt": worktree / "LICENSE",
            "FONT-OFL.txt": FONT_LICENSE,
        }
        for name, src in files.items():
            shutil.copyfile(src, staging / name)
        for name in files:
            (staging / name).replace(output / name)


def export_source(worktree, output, revision, source_paths):
    output.mkdir(parents=True, exist_ok=True)
    snapshot = Path(tempfile.mkdtemp(prefix=f"source-{revision[:8]}-", dir=output))
    for path in source_paths:
        destination = snapshot / path
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(worktree / path, destination)
    (snapshot / "data").mkdir(exist_ok=True)
    for _, _, generated, bundled in FONT_OVERRIDES:
        built_font = worktree / "data" / generated
        source_font = built_font if built_font.is_file() else HERE / "font" / bundled
        shutil.copyfile(source_font, snapshot / "data" / generated)
    shutil.copyfile(FONT_LICENSE, snapshot / "data/FONT-OFL.txt")
    return snapshot


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ref", default="refs/heads/relsola", help="Git revision to localize (default: local relsola branch)")
    parser.add_argument("--output", type=Path, default=ROOT / "build/zh-CN", help="Output directory")
    parser.add_argument("--check", action="store_true", help="Check source anchors and translations without compiling")
    parser.add_argument("--export-source", action="store_true", help="Keep a copy of the localized source files and font in the output directory")
    args = parser.parse_args()
    output = args.output.resolve()
    if not args.check and os.name != "nt":
        parser.error("the executable build requires Windows")
    catalog = json.loads((HERE / "zh-CN.json").read_text(encoding="utf-8"), object_pairs_hook=unique_json_keys)
    try:
        revision = git("rev-parse", "--verify", "--end-of-options", f"{args.ref}^{{commit}}", capture=True).strip()
    except subprocess.CalledProcessError:
        parser.error(f"Cannot resolve {args.ref!r}. Check out the relsola branch or specify an existing revision with --ref.")
    with tempfile.TemporaryDirectory(prefix="radzh-") as temp:
        worktree = Path(temp) / "source"
        git("worktree", "add", "--detach", "--quiet", worktree, revision,
            env={**os.environ, "GIT_LFS_SKIP_SMUDGE": "1"})
        try:
            report, source_paths = apply_localization(worktree, catalog)
            print(f"{revision[:12]}: {report.translated} translations, {len(report.stale)} to review.", flush=True)
            for issue in report.stale:
                print(f"  {issue}", file=sys.stderr, flush=True)
            if not args.check:
                build(worktree, output)
            if args.export_source:
                snapshot = export_source(worktree, output, revision, source_paths)
                print(f"Localized source snapshot: {snapshot}", flush=True)
            if args.check:
                return int(bool(report.stale))
        finally:
            git("worktree", "remove", "--force", worktree)
    print(f"Built {output / 'raddbg.exe'}")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (OSError, ValueError, subprocess.CalledProcessError) as error:
        sys.exit(f"zh-CN build failed: {error}")
