# TypeScript

The work copy has `node_modules` installed with the repo's package manager. `tsc`,
`eslint`, `vitest` and the package scripts resolve from `node_modules/.bin`.

Before editing:
1. Read `package.json`: scripts, package manager, Node/TypeScript versions.
2. Read `tsconfig.json`: `strict`, `paths`, `module`/`moduleResolution`.
3. Read `AGENTS.md` or `CLAUDE.md` for repo commands. Use them instead of inventing style.

Code:
- Keep TypeScript `strict`. No `any`; accept `unknown` and narrow it. Never use `!` to
  silence the compiler - check and throw.
- Prefer discriminated unions and `as const`/`satisfies` over `enum`. Mark data `readonly`;
  avoid mutating arguments. Give exported functions explicit return types.
- Use `import type` for types. Named exports, no default exports in libraries.
- `async/await` over `.then`. No floating promises: await or catch every one. No `async`
  callbacks passed to `forEach`; use `for...of`.
- ESM only; no `require`. Node built-ins use the `node:` prefix.
- Throw `Error` with context; catch only what you handle; never swallow a rejection.
- Validate external JSON at the boundary (zod when present; otherwise check and narrow).
- React/UI: function components, hooks at the top level, stable list keys, no effects for
  derived state.
- Tests: the repo's runner (vitest, jest or `node:test`). One behaviour per test; fake
  timers instead of sleeps; mock only at the boundary; no network in unit tests.
- Run the repo's `format`/`lint` scripts; honour Prettier/ESLint rather than inventing style.
- Do not commit `node_modules/`, `dist/`, build output or lockfile churn the Ticket did
  not ask for. Do not add a dependency unless the Ticket asks.

Run `run_checks` after every edit. If a check fails, read its output and fix the cause.
