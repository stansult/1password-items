# 1Password Items

Search saved 1Password items by title, tag, category, or vault. Preview bulk field changes and tag additions, or create one copy with field replacements.

## Setup

- Python 3.9 or newer
- [1Password CLI 2](https://www.1password.dev/cli/get-started), available as `op` on your PATH
- An authenticated 1Password CLI session with access to the vaults you want to use

On macOS, you can enable CLI authentication in the 1Password desktop app under **Settings → Developer → Integrate with 1Password CLI**.

## Search

```sh
python3 1password-items.py search --category Login --regex --title 'google|gmail'
```

Search immediately displays the first page of numbered results, followed by the displayed range and total. Enter `n` for the next page, `p` for the previous page, or `q` to exit. Navigation options appear only when that page exists. The search menu stays open even when all results fit on one page. For one result, the menu offers `i` to inspect it and `q` to exit, and omits the range summary. For multiple results, enter `i NUMBER` to inspect an item by its original list number.

Inspection shows field names and IDs, sections, types, values, and whether a field supports replacement through `--set`. Passwords, OTP secrets, and unsupported field types display as `[hidden]`. Values in ordinary text fields remain visible, so inspect only where you can display that information. Field lists use the shared pager. After displaying the inspected item, search exits. For field lists spanning multiple pages, use `n` and `p` to navigate and `q` to exit.

All four commands accept the same filters. Combine them to narrow the results.

| Filter | Matches |
| --- | --- |
| `--title TEXT` | A case-insensitive literal substring in the title |
| `--regex` | Interpret supplied `--title` and `--has-tag` filters as regular expressions |
| `--has-tag TAG` | An exact, case-sensitive existing tag; regex with `--regex` |
| `--category CATEGORY` | A 1Password category, such as `Login` |
| `--vault VAULT` | A vault name or ID |

Title searches are literal by default. For example, `--title 'Workday | Aerospace'` treats the pipe as ordinary text. `--regex` enables regex for both `--title` and `--has-tag` when supplied. Title patterns are case-insensitive. Tag patterns are case-sensitive and match any part of any existing tag; use `(?i)` in a tag pattern to ignore case. Without `--regex`, tags match exactly. Other filters, replacement text, and field values remain literal. For an exact title match, use `--regex --title '^Workday \| Aerospace$'`.

For example, find entries with tags under `jobs/`:

```sh
python3 1password-items.py search --regex --has-tag '^jobs/'
```

If both title and tag filters are supplied, an item must match both. Regex filters never match an item with no tags through `--has-tag`.

## Change a field

Replace a title prefix on selected items.

```sh
python3 1password-items.py change --category Login --has-tag Workday \
  --replace 'Myworkdayjobs - ' 'Workday | ' --prefix
```

The default field is `title`. Use `--field` for an existing plain-text field and `--section` to distinguish fields with the same name. Use `--set VALUE` to set the full value or `--replace OLD NEW` for a literal, case-sensitive replacement. Add `--prefix` to limit the replacement to the beginning of the value.

The preview displays both the current and proposed values. The script passes the proposed value as an argument to `op`, so it may be visible to other local processes. Use this command for non-sensitive values.

## Add a tag

```sh
python3 1password-items.py tag 'Google Accounts' --category Login --regex --title 'google|gmail'
```

The tag can be new or already in use. The script keeps existing tags and skips items that already have the requested tag.

## Copy one item

```sh
python3 1password-items.py copy --title 'Workday | Aerospace' \
  --set title 'Workday | Another employer' \
  --set 'website 1' 'https://another.example.com' \
  --set username 'another@example.com'
```

Copy requires a search filter and one or more `--set FIELD VALUE` replacements. If several sources match, page through the results using `n` and `p`, then enter `c` and select exactly one by its numbered search result. Review the source, destination, and field changes, then enter `y` at **Create 1 copy?**. Enter `n` to return to source selection or `q` to cancel.

The destination defaults to the source vault. Use `--to-vault NAME_OR_ID` to choose another vault. Replacements support `title`, existing plain-text fields by name or ID, and existing website URLs using the `website N` labels shown by inspection. For example, `--set 'website 1' 'https://another.example.com'` changes the first website. Numbering follows the source URL order. Replacing a URL preserves its other settings and all other websites. Blank URLs and nonexistent website numbers are rejected. Use `--section NAME_OR_ID` to disambiguate named fields. Specify each target field once. Replacement values appear in your terminal and shell history, so use non-sensitive replacements.

The copy template retains supported field values, including passwords and OTP secrets, along with notes, sections, tags, URLs, and the favorite flag. Credentials are read into memory with `op item get --reveal` and sent to `op item create` through standard input. The source is re-read after confirmation and a detected change stops creation.

Sources with attachments, document content, unsupported field types (including sign-in-provider fields), or unrecognized top-level data are rejected. Passkeys cannot be copied by this JSON-based workflow. Use the 1Password app for those entries. Live-vault preservation has yet to be verified.

Creation is a single CLI operation. A successful run reports the new item ID. Rerunning creates another copy. After a failed or interrupted creation, inspect the destination vault before retrying because the request may have reached 1Password.

## Review and apply changes

Search results, edit previews, and error lists display at most 20 items per page, controlled by the single `PAGE_SIZE` setting in the script. Use `n` for the next page and `p` for the previous page. In edit previews, `c` continues to item selection or returns to confirmation. Visiting a page again keeps the same item numbers and counts each displayed item once toward `shown`. At confirmation, `n` still returns to item selection.

The `change` and `tag` commands require a search filter. Item numbers stay fixed across the whole batch. At the selection prompt, enter one of the following:

- `all` selects the entire batch, including items you haven't previewed.
- `shown` selects every item displayed so far.
- Numbers and ranges such as `1,4,7-11, 20-22` select those items from the batch. Overlapping entries count once.
- `q` quits without applying changes.

Confirm the selection with `y` to apply it, or enter `n` to go back to item selection. If any selected items are still unseen, enter `p` to preview just those items with their original numbers, then confirm again. Items displayed using `p` also count toward `shown`.

Every prompt lists its options vertically. Enter `q` at any prompt to quit immediately. If edits have already been applied, they stay saved. A blank response repeats the prompt without a warning. Invalid input shows a hint and repeats the same prompt.

After confirmation, the script shows how many items it has processed. The counter updates in place in an interactive terminal. Each selected item is saved separately. Successful changes stay applied if a later edit fails. The final summary counts successful edits, skipped errors, and items already up to date. Only errors are listed, with their original preview numbers when available. The script continues after individual errors and exits with status 1 when the batch reports errors. Review the summary before rerunning a command. A search can still match items that were updated, depending on its filters.

If the CLI reports an unsupported field such as `ssoLogin`, edit that item in the 1Password app. Items with existing tags containing commas also need to be tagged in the app.

## Timestamps

Operational output starts with the local date in `[YYYY-MM-DD]`. Primary messages such as counts, questions, input hints, and summaries start with local `[HH:MM:SS]`. Menu choices, input prompts, item rows, error details, and the live progress counter stay undecorated. Help and argument usage errors are also undecorated.

An ending date appears only when the local date at exit differs from the date of the first operational message.

## Verification

Search, selection, title and named-field changes, tag preservation, and continuation after a rejected edit were checked with simulated CLI responses. The unified script's edit commands have yet to be verified against a live test vault.

Run `python3 1password-items.py --help` or append `--help` to any subcommand for more details.

## Run the tests

```sh
python3 -B -m unittest discover -s tests -v
```

The suite runs the script against a shared fake `op` command and needs no 1Password account or credentials. GitHub Actions runs it on pushes and pull requests with Python 3.9 and 3.15. [Live test vault verification](https://github.com/stansult/1password-items/issues/3) is manual.
