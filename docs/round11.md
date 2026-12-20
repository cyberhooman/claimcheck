Small fix in claimcheck.py and tests/test_claimcheck.py. Standard library only.

line_claims() gave a false alarm. A Grep call had pattern "return round" and path ".../cart.py", and its result showed "13:    return round(...)", but the evidence "input" only keeps the pattern, so line 13 of cart.py was not found.

- In load_session, add to each evidence item a key "raw": the full tool input as a JSON string (json.dumps, ensure_ascii=False). Do not send it to the model and do not change the prompt text built in check().
- In line_claims, look for the file name in "raw" when the item has it, otherwise in "input".
- Add a test: a Grep evidence item with input "return round", raw that contains the path to cart.py and lines [13] proves cart.py:13, so nothing is flagged.

Run python -m unittest discover -s tests and keep every test passing.
