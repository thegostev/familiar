# Heim and the vault

These repos live under Alex's Obsidian vault (`Utvikling/1 - Code/`) or next to it. They are
public GitHub repos, even though the vault is not.

## Where things are

Heim is at `~/Documents/Obsidian/Heim/`. A work copy lives under `~/familiar-work/`, so read
Heim with `run_command`; read_file and write_file cannot leave the work copy.

- `design/tokens/` - CSS color and type tokens (`reading.css`, `minnesotere.css`). Copy the
  values into the repo's CSS when a page needs the house colors or fonts.
- `design/themes/` - six page themes (HTML + CSS). Copy the theme a page needs.
- `design/components/` - ready HTML cards (charts, quotes, timelines). Copy the block.
- `design/resume-styles/` - resume HTML templates with fonts. Use for resume output.
- `tools/playwright-wrapper/` - turns a plain-English goal into a stock Playwright spec;
  `npx playwright test` runs it. Use when a UI change needs a browser check.
- `docs/agents/` - issue tracker, triage labels, domain notes. Read when a Ticket cites them.
- `claude/skills/` - full Claude skills for interactive use. Not for Familiar; load_guide
  has the short method Guides.
- `agents/` - long-running agent designs (including Familiar). Read, do not edit.
- `sync/` - copies the agent layer into vaults. Never run it from a work copy.

Rules:
- Never write personal data, real names, chat ids, API keys or tokens into code, tests,
  fixtures, docs or commit messages. Use fake people and fake ids.
- Secrets live in `~/.secrets/*.env` or the macOS Keychain. Read them from the environment;
  never print them and never create a `.env` in a repo.
- Obsidian-safe file names: no `: [ ] # ^ | \ * " ? < >`. Use ` - ` instead of `:`.
- Markdown in the vault is often iCloud-synced. Write the file once; do not rewrite the vault.
- Respect the repo's own `CLAUDE.md`/`AGENTS.md` over this guide.

If a Ticket asks you to change a Heim file, record an assumption: the work copy cannot
publish it.
