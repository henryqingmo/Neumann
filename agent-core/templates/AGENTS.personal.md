# Personal vault

Neumann's personal-deployment memory. Personal projects and general CS only: no TikTok code, docs, tickets or logs ever go in here.

- Page rules: `neumann schema`. Read them before writing any page.
- What's in the vault and how far to trust it: `neumann status`, and `neumann read <page-id>` for a single page.
- Check the wiki: `neumann lint`. Check drafts: `neumann check`.
- Skills for the work itself: `neumann-ingest`, `neumann-query`, `neumann-review`, `neumann-verify`.

## Rules

- New or changed knowledge goes to `drafts/` first. Only the user moves it into `wiki/`, by running `neumann promote <id>`.
- Cite raw evidence (`https://`, `repo://`, `raw/`), never another wiki page. Link related pages in the body instead. `neumann cite` prints a correct source entry.
- Tag your own reasoning `^[inferred]`.
- Never add a `verified` entry. Only the user confirms pages, by running `neumann verify <id>`.
- Don't edit `wiki/index.md` or `wiki/log.md`. Promote and verify maintain them.
- Don't edit `wiki/` directly, and never commit with `--no-verify`. Promote and verify commit their own changes, and the pre-commit hook checks lint and matching log entries.
