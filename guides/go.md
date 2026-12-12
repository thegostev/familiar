# Go

The work copy is a Go module and `go mod download` has run. The module cache is shared,
so the first build may still fetch; that is normal.

Before editing:
1. Read `go.mod` (module path, Go version) and `go.work` if present.
2. Read `AGENTS.md` or `CLAUDE.md` for repo commands. Use them instead of guessing.

Code:
- Run `gofmt -w` on every file you touch. Group imports stdlib, third party, local;
  remove unused imports.
- Return errors; do not panic for expected failures. Add context with
  `fmt.Errorf("reading config: %w", err)` so `errors.Is/As` still works.
- Accept interfaces, return concrete types. Define an interface where it is used,
  not where it is implemented. Keep interfaces small (one or two methods).
- Pass `context.Context` as the first parameter; handle cancellation and deadlines.
- Use `log/slog` for structured logs in servers and libraries; no `fmt.Println`.
- Concurrency: every goroutine has an owner and a stop path. Guard shared state with
  `sync.Mutex` or channels. Run `go test -race ./...` when tests exist.
- Time: `time.Now().UTC()` with explicit layouts; inject a clock for tests.
- JSON: explicit struct tags; `json.Decoder` with `DisallowUnknownFields` when strict.
- Small functions. Table-driven tests with `t.Run`; use `t.Parallel()` only with isolated state.
- No `init()` unless unavoidable. No mutable package-level state. No new dependency
  unless the Ticket asks.
- Tests: `go test ./...`; use `testing`, `httptest` and `t.TempDir()`. Unit tests never hit
  the network.

Run `run_checks` after every edit. If a check fails, read its output and fix the cause.
