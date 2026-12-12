- Keep changes small. One issue, one PR.
- The Stack guide in your system prompt has the language's rules. Follow it. This file has
  only the rules that hold in every language.
- Write the failing test first when the repo has a test setup, then the code, then refactor.
- Test folders mirror the source: tests/unit, tests/integration, tests/contract.
- A script that changes files must support --dry-run.
- Never hardcode a key, token or password. Read them from environment variables.
- File and folder names: never use : [ ] # ^ | \ * " ? < >. Use " - " instead of ":".
- Add a dependency only when the work needs it. Justify it in the PR body; never add one
  silently.
- Prefer working code over clever code. Make failures visible in logs.
