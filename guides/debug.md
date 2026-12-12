# Debug

Use this when a check, test or command fails and the cause is not obvious.

1. Reproduce it with the smallest command that still fails. Save the exact error text.
2. Read the output before changing anything: the failing assertion, the traceback's last
   frame in project code, the exit code. Do not guess from the test name.
3. Find the boundary: is the input wrong, the state stale, the environment missing, or the
   logic wrong? Print or inspect the value at the boundary; do not scatter prints.
4. Form one hypothesis and test it. Change one thing at a time.
5. Fix the cause, not the symptom. Do not weaken the test, skip it, or add a sleep to pass.
6. Add a regression test for the bug if the repo has tests. Run the full checks again.

If the failure is environmental (missing tool, network, permissions), say so in an
assumption and continue with the part that can be verified.
