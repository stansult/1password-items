#!/usr/bin/env python3
"""Search, edit, tag, and copy 1Password items using the official op CLI."""

import argparse
import copy
import json
import re
import subprocess
import sys
from dataclasses import dataclass
from datetime import datetime


PAGE_SIZE = 20
TEXT_FIELD_TYPES = {"STRING", "EMAIL", "PHONE", "URL"}


class RunOutput:
    def __init__(self, now):
        self.now = now
        self.first_date = None
        self.date_stream = None

    def begin(self, current=None, *, file=None):
        if self.first_date is None:
            stream = sys.stdout if file is None else file
            current = self.now() if current is None else current
            self.first_date = current.date()
            self.date_stream = stream
            print(f"[{self.first_date.isoformat()}]", file=stream, flush=True)

    def message(self, message, *, file=None):
        stream = sys.stdout if file is None else file
        current = self.now()
        self.begin(current, file=stream)
        print(f"[{current:%H:%M:%S}] {message}", file=stream, flush=True)

    def cli_message(self, message, details):
        self.message(message, file=sys.stderr)
        if details and details.strip():
            print(details.rstrip(), file=sys.stderr, flush=True)

    def finish(self):
        if self.first_date is not None:
            ending_date = self.now().date()
            if ending_date != self.first_date:
                print(f"[{ending_date.isoformat()}]", file=self.date_stream, flush=True)


@dataclass
class Edit:
    arguments: list[str]
    preview: str


def op_json(*arguments, output=None, input=None):
    result = subprocess.run(
        ["op", *arguments, "--format", "json"],
        input=input,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        check=True,
    )
    if output is not None and result.stderr.strip():
        output.cli_message("1Password CLI diagnostic.", result.stderr)
    return json.loads(result.stdout)


def search_items(output, args):
    filters = []
    if args.category:
        filters.extend(["--categories", args.category])
    if args.vault:
        filters.extend(["--vault", args.vault])

    matches = [
        item for item in op_json("item", "list", *filters, output=output)
        if (args.title is None or args.title.search(item["title"]))
        and (args.has_tag is None or any(args.has_tag.search(tag) for tag in (item.get("tags") or [])))
        and not item.get("archived", False)
    ]
    return sorted(matches, key=lambda item: item["title"].casefold())


def describe(item):
    return f"{item['title']!r} [{item['vault']['name']}] ({item['category']})"


def get_item(item, *, reveal=False):
    flags = ["--reveal"] if reveal else []
    return op_json("item", "get", item["id"], "--vault", item["vault"]["id"], *flags)


def find_text_field(details, name, section):
    sections = {entry["id"]: entry for entry in details.get("sections", [])}
    matches = []
    for field in details.get("fields", []):
        reference = field.get("section") or {}
        owner = sections.get(reference.get("id"), reference)
        if name not in (field.get("id"), field.get("label")):
            continue
        if section is not None and section not in (owner.get("id"), owner.get("label")):
            continue
        matches.append((field, owner))

    if len(matches) != 1:
        raise ValueError("field is missing or ambiguous; check its name and --section")
    field, owner = matches[0]
    if field["type"] not in TEXT_FIELD_TYPES:
        raise ValueError("field is not a supported plain-text field")

    return field, owner


def field_assignment(details, name, section):
    field, owner = find_text_field(details, name, section)
    parts = [owner["id"], field["id"]] if owner else [field["id"]]
    if not all(re.fullmatch(r"[a-zA-Z0-9_]+", part) for part in parts):
        raise ValueError("field or section ID cannot be used in a CLI assignment")
    return ".".join(parts), field.get("value") or ""


def prepare_edit(args, item, details=None):
    if args.command == "tag":
        tags = (details if details is not None else item).get("tags") or []
        if args.tag_name in tags:
            return None
        if any("," in tag for tag in tags):
            raise ValueError("an existing tag contains a comma; use the Mac app")
        return Edit(["--tags", ",".join([*tags, args.tag_name])],
                    f"add tag {args.tag_name!r}")

    if args.field == "title":
        assignment = None
        old_value = item["title"]
    else:
        if details is None:
            details = get_item(item)
        assignment, old_value = field_assignment(details, args.field, args.section)

    if args.replace is None:
        new_value = args.set_value
    else:
        old_text, replacement = args.replace
        if args.prefix:
            if not old_value.startswith(old_text):
                return None
            new_value = replacement + old_value[len(old_text):]
        else:
            new_value = old_value.replace(old_text, replacement)

    if new_value == old_value:
        return None
    if assignment is None:
        if not new_value.strip():
            raise ValueError("the new title is blank")
        arguments = ["--title", new_value]
    else:
        arguments = [f"{assignment}={new_value}"]
    return Edit(arguments, f"{old_value!r} → {new_value!r}")


class QuitDialog(Exception):
    """The user quit the command or closed its input."""


def ask(output, question, options, *, pending_edit=False, parse=None, input_label=None):
    keys = [key for label, _ in options for key in label.split(" / ")]
    if "q" not in keys:
        quit_label = "Quit without applying changes" if pending_edit else "Quit"
        options = [*options, ("q", quit_label)]
        keys.append("q")
    width = max(len(key) for key, _ in options)
    if question is not None:
        output.message(question)
    print()
    for key, label in options:
        print(f"  {key:<{width}}    {label}")
    print()

    while True:
        try:
            answer = input(input_label or ("Selection: " if parse else "Choice: ")).strip().casefold()
        except EOFError:
            raise QuitDialog from None
        finally:
            if not sys.stdin.isatty() or not sys.stdout.isatty():
                print()
        if answer == "q":
            raise QuitDialog
        if not answer:
            continue
        if parse:
            try:
                return parse(answer)
            except ValueError as error:
                output.message(error)
        else:
            answer = {"yes": "y", "no": "n"}.get(answer, answer)
            if answer in keys:
                return answer
            output.message(f"Enter {', '.join(keys[:-1])}, or {keys[-1]}.")


def show_pages(output, rows, *, kind, stop_option, pending_edit=False, inspect=None):
    shown = set()
    start = 0
    while start < len(rows):
        end = min(start + PAGE_SIZE, len(rows))
        output.begin()
        print()
        for row in rows[start:end]:
            print(row)
        print()
        shown.update(range(start, end))
        summary = f"Showing {start + 1}–{end} of {len(rows)} {kind}{'' if len(rows) == 1 else 's'}."
        if len(rows) <= PAGE_SIZE and inspect is None:
            output.message(summary)
            break

        options = []
        if end < len(rows):
            options.append(("n", "Next page"))
        if start:
            options.append(("p", "Previous page"))
        if inspect is not None:
            options.append(("i", "Inspect item") if len(rows) == 1
                           else ("i 3", "Example: inspect item 3"))
        if stop_option is not None:
            options.append(stop_option)
        else:
            options.append(("q", "Exit search" if kind == "result" else "Quit"))

        def parse_action(answer):
            if answer in {key for key, _ in options if key != "i 3"}:
                return answer
            if inspect is not None:
                if len(rows) == 1 and answer == "i":
                    return ("inspect", 0)
                match = re.fullmatch(r"i\s+([0-9]+)", answer)
                if len(rows) > 1 and match:
                    try:
                        number = int(match[1])
                    except ValueError:
                        number = 0
                    if 1 <= number <= len(rows):
                        return ("inspect", number - 1)
                    raise ValueError(f"Use an item number from 1 to {len(rows)}.")
            choices = ", ".join(key for key, _ in options)
            raise ValueError(f"Enter one of: {choices}.")

        # Only search pages accept inspection commands.
        parser = parse_action if inspect is not None else None
        question = None if inspect is not None and len(rows) == 1 else summary
        choice = ask(output, question, options, pending_edit=pending_edit,
                     parse=parser, input_label="Choice: ")
        if isinstance(choice, tuple):
            inspect(choice[1])
            break
        if choice == "i":
            inspect(0)
            break
        if choice == "n":
            start = end
        elif choice == "p":
            start -= PAGE_SIZE
        else:
            break
    return shown


def show_errors(output, errors):
    try:
        show_pages(output, errors, kind="error", stop_option=None)
    except QuitDialog:
        pass


def edit_error(error):
    if isinstance(error, subprocess.CalledProcessError):
        detail = " ".join((error.stderr or "").split())
        message = f"1Password CLI exited with status {error.returncode}"
        return f"{message}: {detail}" if detail else message
    return str(error)


def parse_selection(answer, count, shown):
    if answer == "all":
        return list(range(count))
    if answer == "shown":
        return sorted(shown)

    selected = set()
    for part in answer.split(","):
        match = re.fullmatch(r"([0-9]+)(?:\s*-\s*([0-9]+))?", part.strip())
        if not match:
            raise ValueError("Enter all, shown, item numbers or ranges, or q.")
        try:
            first = int(match[1])
            last = int(match[2]) if match[2] is not None else first
        except ValueError:
            raise ValueError(f"Use item numbers from 1 to {count}.") from None
        if not 1 <= first <= last <= count:
            raise ValueError(f"Use item numbers from 1 to {count} and ranges in ascending order.")
        selected.update(range(first - 1, last))
    return sorted(selected)


def confirm_selection(output, rows, selected, shown):
    while True:
        unseen = [index for index in selected if index not in shown]
        count = len(selected)
        question = f"Apply changes to {count} {'item' if count == 1 else 'items'}?"
        options = [("y", "Apply changes"), ("n", "Go back to item selection")]
        if unseen:
            remaining = len(unseen)
            unseen_message = (
                "1 item hasn't been previewed." if remaining == 1
                else f"{remaining} items haven't been previewed."
            )
            question = f"{question} {unseen_message}"
            options.append(("p", f"Preview the {remaining} unseen {'item' if remaining == 1 else 'items'}"))

        answer = ask(output, question, options, pending_edit=True)
        if answer != "p":
            return answer == "y"
        displayed = show_pages(
            output, [rows[index] for index in unseen], kind="unseen selected item",
            stop_option=("c", "Return to confirmation"), pending_edit=True,
        )
        shown.update(unseen[index] for index in displayed)


def select_items(output, rows):
    count = len(rows)
    shown = show_pages(
        output, rows, kind="proposed change", stop_option=("c", "Continue to item selection"), pending_edit=True,
    )
    while True:
        selected = ask(
            output, f"You previewed {len(shown)} of {count} proposed changes.",
            [
                ("all", f"Select all {count} items" if count > 1 else "Select the only item"),
                ("shown", f"Select the {len(shown)} previewed items" if len(shown) > 1
                 else "Select the previewed item"),
                ("3-5,8", "Example: select items 3, 4, 5, and 8"),
            ],
            pending_edit=True,
            parse=lambda answer: parse_selection(answer, count, shown),
        )
        if confirm_selection(output, rows, selected, shown):
            return selected


def report_edit_progress(processed, total, *, inline):
    prefix = "\r" if inline and processed else ""
    end = "" if inline and processed < total else "\n"
    print(f"{prefix}Applying changes… {processed}/{total} items processed.", end=end, flush=True)


def apply_edits(output, args, items):
    planned = []
    errors = []
    for item in items:
        try:
            edit = prepare_edit(args, item)
        except (ValueError, subprocess.CalledProcessError) as error:
            errors.append(f"Skipped {describe(item)} — {edit_error(error)}")
            continue
        if edit is not None:
            planned.append((item, edit))

    if not planned:
        output.message("No changes to apply.")
        if errors:
            output.message(f"Skipped due to errors: {len(errors)}.")
            show_errors(output, errors)
        return int(bool(errors))

    output.message(f"{len(planned)} proposed changes.")
    try:
        selected = select_items(output, [
            f"{number}. {describe(item)} — {edit.preview}"
            for number, (item, edit) in enumerate(planned, start=1)
        ])
    except QuitDialog:
        output.message("Canceled.")
        return 0

    applied = 0
    up_to_date = 0
    total = len(selected)
    inline = sys.stdout.isatty()
    for processed, index in enumerate(selected):
        if inline or processed == 0:
            report_edit_progress(processed, total, inline=inline)
        item, edit = planned[index]
        try:
            current = get_item(item)
            if current["title"] != item["title"] or current.get("archived", False):
                raise ValueError("item changed since the preview; run the command again")
            refreshed = prepare_edit(args, current, current)
            if refreshed is None:
                up_to_date += 1
                continue
            if args.command == "change" and refreshed != edit:
                raise ValueError("field changed since the preview; run the command again")
            subprocess.run(
                ["op", "item", "edit", item["id"], "--vault", item["vault"]["id"],
                 *refreshed.arguments],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.PIPE,
                text=True,
                check=True,
            )
        except (ValueError, subprocess.CalledProcessError) as error:
            errors.append(f"{index + 1}. Skipped {describe(item)} — {edit_error(error)}")
            continue
        applied += 1

    if inline:
        report_edit_progress(total, total, inline=True)
    changes = "change" if applied == 1 else "changes"
    output.message(f"Applied {applied} {changes}. Skipped due to errors: {len(errors)}.")
    if up_to_date:
        output.message(f"Already up to date: {up_to_date}.")
    show_errors(output, errors)
    return int(bool(errors))


def inspect_item(output, item):
    try:
        details = get_item(item)
    except subprocess.CalledProcessError as error:
        output.message(f"Could not inspect the item (exit {error.returncode}).", file=sys.stderr)
        return

    output.message(f"Inspecting {describe(details)}")
    sections = {section["id"]: section.get("label", section["id"])
                for section in details.get("sections", [])}
    rows = [f"title | — | Title | {details['title']!r} | yes"]
    visible_types = TEXT_FIELD_TYPES | {"DATE", "MONTH_YEAR"}
    for field in details.get("fields", []):
        section = field.get("section") or {}
        section_name = sections.get(section.get("id"), section.get("label", "—"))
        field_type = field.get("type", "UNKNOWN")
        sensitive = (field_type not in visible_types or field.get("concealed")
                     or field.get("purpose") == "PASSWORD")
        value = "[hidden]" if sensitive else repr(field.get("value") or "")
        name = field.get("label") or field.get("id", "Unnamed")
        field_id = field.get("id", "")
        identifier = f"{name} ({field_id})" if name != field_id else name
        replaceable = "yes" if field_type in TEXT_FIELD_TYPES and not sensitive else "no"
        rows.append(f"{identifier} | {section_name} | {field_type} | {value} | {replaceable}")
    for number, url in enumerate(details.get("urls", []), start=1):
        rows.append(f"website {number} | — | Website | {url.get('href', '')!r} | yes")
    if details.get("tags"):
        rows.append(f"tags | — | Tags | {details['tags']!r} | no")
    for attachment in details.get("files", []):
        rows.append(f"attachment | — | File | {attachment.get('name', 'Unnamed')!r} | no")
    if details.get("passkeys"):
        rows.append("passkeys | — | Passkey | [hidden] | no")
    print("Field (ID) | Section | Type | Value | Replaceable by copy")
    show_pages(output, rows, kind="field", stop_option=None)


def choose_source(output, items):
    if len(items) == 1:
        return items[0]

    rows = [f"{number}. {describe(item)}" for number, item in enumerate(items, start=1)]
    show_pages(output, rows, kind="source item",
               stop_option=("c", "Choose one source item"), pending_edit=True)

    def parse_source(answer):
        if not re.fullmatch(r"[0-9]+", answer):
            raise ValueError("Enter exactly one source item number, or q.")
        try:
            number = int(answer)
        except ValueError:
            raise ValueError(f"Use a source item number from 1 to {len(items)}.") from None
        if not 1 <= number <= len(items):
            raise ValueError(f"Use a source item number from 1 to {len(items)}.")
        return items[number - 1]

    return ask(output, "Choose one source item to copy.",
               [("number", "Select one source item by its list number")],
               pending_edit=True, parse=parse_source)


def copy_template(source):
    content_keys = {"title", "category", "fields", "sections", "tags", "urls", "favorite"}
    metadata_keys = {
        "id", "vault", "version", "created_at", "updated_at", "last_edited_by",
        "additional_information", "archived", "files",
    }
    if source.get("archived"):
        raise ValueError("The source is archived. Choose an active item.")
    if source.get("files") or source.get("category") == "DOCUMENT":
        raise ValueError("Copying items with attachments or document content is unsupported.")
    if set(source) - content_keys - metadata_keys:
        raise ValueError("The source contains data this copy command cannot preserve.")
    supported_types = {"STRING", "CONCEALED", "EMAIL", "URL", "DATE", "MONTH_YEAR", "PHONE", "OTP"}
    for field in source.get("fields", []):
        if field.get("type") not in supported_types:
            raise ValueError("The source contains an unsupported field type, such as a sign-in provider or passkey.")
    return copy.deepcopy({key: source[key] for key in content_keys if key in source})


def prepare_copy(source, replacements, section):
    template = copy_template(source)
    preview = []
    replaced = set()
    for name, value in replacements:
        if name == "title":
            if not value.strip():
                raise ValueError("The new title is blank.")
            field = template
            key = "title"
            identity = ("title",)
        elif name == "website" or name.startswith("website "):
            match = re.fullmatch(r"website ([1-9][0-9]*)", name)
            urls = template.get("urls") or []
            try:
                number = int(match[1]) if match else 0
            except ValueError:
                number = 0
            if not 1 <= number <= len(urls):
                raise ValueError(
                    f"Invalid website reference {name!r}. "
                    f"Use an existing 'website N' label from inspection ({len(urls)} websites available)."
                )
            if not value.strip():
                raise ValueError("The replacement website URL is blank.")
            field = urls[number - 1]
            key = "href"
            identity = ("website", number)
        else:
            field, owner = find_text_field(template, name, section)
            key = "value"
            identity = (owner.get("id"), field["id"])
        if identity in replaced:
            raise ValueError("Each target field may be specified only once.")
        replaced.add(identity)
        old_value = field.get(key) or ""
        field[key] = value
        preview.append(f"{name}: {old_value!r} → {value!r}")
    return template, preview


def copy_item(output, args, items):
    try:
        while True:
            item = choose_source(output, items)
            source = get_item(item, reveal=True)
            template, preview = prepare_copy(source, args.replacements, args.section)
            destination = args.to_vault or source["vault"]["id"]
            output.message("Proposed copy.")
            print(f"Source: {describe(source)}")
            print(f"Destination vault: {args.to_vault or source['vault']['name']}")
            show_pages(output, preview, kind="field replacement",
                       stop_option=("c", "Continue to confirmation"), pending_edit=True)
            if ask(output, "Create 1 copy?", [
                ("y", "Create the copy"), ("n", "Go back to source selection"),
            ], pending_edit=True) == "y":
                break

        current = get_item(item, reveal=True)
        if current != source:
            raise ValueError("The source changed since the preview. Run copy again to review it.")
        output.message("Creating copy…")
        try:
            created = op_json("item", "create", "-", "--vault", destination,
                              input=json.dumps(template))
        except subprocess.CalledProcessError as error:
            output.message(f"Copy creation failed (exit {error.returncode}). "
                           "Check the destination vault before retrying.", file=sys.stderr)
            return 1
        output.message(f"Created 1 copy. Item ID: {created['id']}.")
        return 0
    except QuitDialog:
        output.message("Canceled.")
        return 0
    except ValueError as error:
        output.message(str(error), file=sys.stderr)
        return 1


def parse_arguments():
    parser = argparse.ArgumentParser(description=__doc__)
    filters = argparse.ArgumentParser(add_help=False)
    filters.add_argument("--title", metavar="TEXT",
                         help="case-insensitive literal title substring; use --regex for a pattern")
    filters.add_argument("--regex", action="store_true",
                         help="interpret --title and --has-tag as regular expressions")
    filters.add_argument("--has-tag", help="match an exact, case-sensitive tag; use --regex for a pattern")
    filters.add_argument("--category", help="1Password category, such as Login")
    filters.add_argument("--vault", help="vault name or ID")

    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("search", parents=[filters], help="count and optionally list matching items")
    change = commands.add_parser("change", parents=[filters], help="preview and edit a field")
    change.add_argument("--field", default="title", help="title or an existing plain-text field")
    change.add_argument("--section", help="section name or ID for a named field")
    operation = change.add_mutually_exclusive_group(required=True)
    operation.add_argument("--set", dest="set_value", metavar="VALUE", help="set the entire value")
    operation.add_argument("--replace", nargs=2, metavar=("OLD", "NEW"),
                           help="replace literal, case-sensitive text")
    change.add_argument("--prefix", action="store_true", help="replace only a leading match")
    tag = commands.add_parser("tag", parents=[filters], help="preview and add a tag")
    tag.add_argument("tag_name", help="existing or new tag name")

    duplicate = commands.add_parser("copy", parents=[filters], help="copy one item with field replacements")
    duplicate.add_argument("--set", dest="replacements", nargs=2, action="append", required=True,
                           metavar=("FIELD", "VALUE"), help="replace title, an existing plain-text field, or website N; repeat for multiple fields")
    duplicate.add_argument("--section", help="section name or ID for named fields")
    duplicate.add_argument("--to-vault", help="destination vault name or ID; defaults to the source vault")

    args = parser.parse_args()
    if args.command != "search" and not any(
        (args.title, args.has_tag, args.category, args.vault)
    ):
        parser.error("specify at least one search filter")
    if args.regex and args.title is None and args.has_tag is None:
        parser.error("--regex requires --title or --has-tag")
    for name, flags in (("title", re.IGNORECASE), ("has_tag", 0)):
        value = getattr(args, name)
        if value is None:
            continue
        pattern = value if args.regex else re.escape(value)
        if name == "has_tag" and not args.regex:
            pattern = r"\A" + pattern + r"\Z"
        try:
            setattr(args, name, re.compile(pattern, flags))
        except re.error as error:
            parser.error(f"invalid --{name.replace('_', '-')} pattern: {error}")
    if args.command == "change":
        if args.prefix and args.replace is None:
            parser.error("--prefix requires --replace")
        if args.replace is not None and not args.replace[0]:
            parser.error("--replace requires nonempty OLD text")
        if args.field == "title" and args.section is not None:
            parser.error("--section applies only to named fields")
    if args.command == "tag":
        args.tag_name = args.tag_name.strip()
        if not args.tag_name or "," in args.tag_name:
            parser.error("enter a nonempty tag name without commas")
    return args


def main(*, now=datetime.now):
    args = parse_arguments()
    output = RunOutput(now)
    try:
        items = search_items(output, args)
        if not items:
            output.message("No matching items.")
            return 0
        if args.command == "search":
            show_pages(
                output,
                [f"{number}. {describe(item)}" for number, item in enumerate(items, start=1)],
                kind="result", stop_option=None,
                inspect=lambda index: inspect_item(output, items[index]),
            )
            return 0
        if args.command == "copy":
            return copy_item(output, args, items)
        return apply_edits(output, args, items)
    except FileNotFoundError:
        output.message("The 1Password CLI (op) is missing from PATH.", file=sys.stderr)
        return 1
    except subprocess.CalledProcessError as error:
        output.cli_message(f"1Password CLI failed (exit {error.returncode}).", error.stderr)
        return 1
    except QuitDialog:
        return 0
    finally:
        output.finish()


if __name__ == "__main__":
    sys.exit(main())
