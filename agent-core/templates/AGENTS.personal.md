# Personal vault

Neumann's personal-deployment memory. Personal projects and general CS only: no TikTok code, docs, tickets or logs ever go in here.

- Page rules: `neumann schema`. Read them before writing any page.
- Find pages with `neumann search "<terms>" --related 3` and trace connections with `neumann related <page-id>`. Read the full page and trust checks with `neumann read <page-id>`.
- Check the wiki: `neumann lint`. Check drafts: `neumann check`.
- Use `neumann-video` for recordings and `neumann-ingest`, `neumann-query`, `neumann-review`, `neumann-verify` for the rest of the library.

For engineering work, follow neumann-task. Read `neumann experience history <workflow>`, use one owner per task and finish with a structured report. Recheck evidence and permissions. Only the user promotes a proposed skill.

For teaching, run `neumann mentor context <topic>` and follow neumann-teach. Use `--mode quiz` before recall to withhold worked examples. Record teaching feedback only when explicitly given. Only the user can approve a proposed teaching change.

## Rules

- New or changed knowledge goes to `drafts/` first. Only the user moves it into `wiki/`, by running `neumann promote <id>`.
- Cite raw evidence (`https://`, `repo://`, `raw/`), never another wiki page. Link related pages in the body instead. `neumann cite` prints a correct source entry.
- Tag your own reasoning `^[inferred]`.
- Never add a `verified` entry. Only the user confirms pages, by running `neumann verify <id>`.
- Don't edit `wiki/index.md` or `wiki/log.md`. Promote and verify maintain them.
- Don't edit `wiki/` directly, and never commit with `--no-verify`. Promote and verify commit their own changes, and the pre-commit hook checks lint and matching log entries.
