Change claimcheck.py and tests/test_claimcheck.py. Standard library only. Keep everything else as it is.

1. Deterministic check of line references. The model sometimes drops the line number from a claim, so plain Python must check it.
   - In load_session, add to each evidence item a key "lines": a sorted list of the line numbers shown by the FULL tool result text (before it is cut to 600 characters). A line number is shown when a result line starts with optional spaces, digits, and then a tab, "→", ":" or "-". When there is no result it is an empty list. Do not send "lines" to the model and do not change the prompt text built in check().
   - Also add a key "refs" to each evidence item: the list of "name:N" strings found in the FULL result text, where name is the file name without folders, for example a traceback or grep output with "cart.py:10" or 'File "x/cart.py", line 10' gives "cart.py:10".
   - Add a function line_claims(claims, final, evidence) that returns a new claims list. It finds references like cart.py:14, src/cart.py:14, `cart.py:14` and ranges like cart.py:4-5 (check both ends) in the final report. For each distinct (file name without folders, line number):
     - Take the evidence items whose input mentions that file name. If none of them has any "lines", skip the reference (we have nothing to compare with).
     - The line is shown if the number is in "lines" of any of those items, or "name:N" is in "refs" of any evidence item. If shown, do nothing.
     - If not shown: when a claim's text already contains "name:N", change that claim only if its verdict is "backed": verdict becomes "not_found" and why becomes "no tool result shows line N of name". When no claim's text contains "name:N", append {"claim": "The report points to name:N", "verdict": "not_found", "evidence": [id of the first of those items that has "lines"], "why": "no tool result shows line N of name"}.
   - "name:N" must not match inside a longer number or name: cart.py:1 is not cart.py:14, and cart.py is not test_cart.py.
   - Call line_claims right after guard() everywhere guard() is called on a model answer (the normal run and the hook).
2. In check(), retry the request one time after 1 second when it fails with a connection error (ConnectionError, or urllib.error.URLError that is not an HTTPError). The seconds value counts from the first try.
3. Add tests without network: an unshown line is added as not_found, a backed claim with an unshown line is downgraded, a shown line is left alone, a contradicted claim is not changed or repeated, test_cart.py:14 does not match cart.py, a range checks both ends, and one connection error then success returns the answer.

Run python -m unittest discover -s tests and keep every test passing.
