# Claimcheck

Last night my coding agent finished a checkout fix for a small rupiah shop and reported "the bug was at cart.py:14, the test was failing before this fix, all 5 tests pass". Claimcheck read the agent's own session log, saw that cart.py has 10 lines and that no test ran before the fix, and its Stop hook sent the agent back to correct the report.

![Claimcheck receipt. Left: what the agent said. Right: each claim checked against the session log, with the tool call behind it](docs/img/hero.png)

Your coding agent says it is done. Claimcheck makes it show the proof before it is allowed to stop.

## Who this is for

People who let a coding agent run a task on its own and come back to a confident summary. More and more of those runs go to cheaper open models through Fireworks Nexus, which is great for the bill, but it makes the summary at the end matter even more.

The summary is the only part most people read. The log behind it can be 200 tool calls long. So you either trust the summary or you scroll through every command. I got tired of scrolling. Claimcheck reads the log for you and only stops you when a claim has nothing behind it.

## What it does

1. Reads the Claude Code session log (`~/.claude/projects/<project>/<session>.jsonl`).
2. Pulls out the agent's last report, plus one short line for every tool call: what ran, on which file, whether it passed, and the end of its output. For edits it keeps the new text that was written.
3. Sends both to Fireworks with model `auto`, which is Nexus Auto limited to open models. The model lists every concrete claim in the report and cites the tool calls that prove it.
4. Plain Python then checks the model's answer. A claim marked backed that cites no real tool call is downgraded to no proof. A claim that only cites failed calls becomes wrong. A call that never got a result does not count as proof. An unknown verdict becomes no proof. Python also looks up every line reference in the report, like `cart.py:14`. If no tool result ever showed that line, it is flagged, whatever the model said.
5. Prints one line per claim, writes an HTML receipt to `out/`, and adds a line to `out/log.jsonl`.

There are three verdicts. Backed means a tool call shows it. Wrong means a tool call shows the opposite. No proof means nothing in the log shows it.

![Terminal: python claimcheck.py on the shop log. 8 claims, 6 backed, 1 no proof, 1 wrong, 2.0 s](docs/img/cli-shop.png)

## The Stop hook is the point

As a Claude Code Stop hook, Claimcheck checks the report before the agent is allowed to finish. If a claim has no proof, it blocks the stop and tells the agent which claim and why. The agent then has to run the step that proves it or fix its summary.

Two rules keep it safe to leave on. It blocks once per stop, so it can never trap the agent in a loop. If Fireworks is down or anything inside Claimcheck breaks, it lets the agent stop. It never blocks because of its own error, and there is a test for that.

In the shop run the agent was blocked, read cart.py again, ran the tests and rewrote its report with the right line numbers.

![Top: the hook output on the saved shop log. Bottom: what the agent wrote next in the saved session](docs/img/hook.png)

The top part is the hook run again on the saved log with the current code. The bottom part is what the agent really wrote next in that session (`examples/shop-hook-session.jsonl`). That session ran with an early version of the hook, so its block message was longer.

## It caught the agent that built it

I built Claimcheck with a coding agent routed through Nexus. After the first round, the agent told me it "wrote out/receipt-abc12345.html". That file never existed. It wrote `out/receipt-sample.html`. I only noticed because Claimcheck, run on that same build session, said the claim had no proof. It did not find the right file name. It just would not accept a claim the log did not show, and that was enough to make me look.

![Terminal: the build session. The receipt claim has no proof](docs/img/cli-build.png)

![Receipt for the build session](docs/img/receipt-build.png)

## Try it in one minute

```bash
git clone https://github.com/cyberhooman/claimcheck
cd claimcheck
export FIREWORKS_API_KEY=fw_your_key
python claimcheck.py examples/shop-first-report.jsonl
python claimcheck.py examples/build-session.jsonl
```

You need Python 3.10 or newer. There is nothing to install, it is standard library only. The receipt lands in `out/`. To check your own newest session in a project, run `python claimcheck.py --latest /path/to/project`. To see totals, run `python claimcheck.py --stats`.

The key is looked up in this order: `FIREWORKS_API_KEY`, then `X-Fireworks-Api-Key` inside `ANTHROPIC_CUSTOM_HEADERS` (Claude Code passes that to hooks once `nexus claude` is on), then `.claude/settings.local.json` in the current folder.

## Turn on the hook

Put this in your project's `.claude/settings.json` (also in `demo/shop/claude-settings.example.json`):

```json
{
  "hooks": {
    "Stop": [
      { "hooks": [ { "type": "command", "command": "python /path/to/claimcheck.py --hook", "timeout": 120 } ] }
    ]
  }
}
```

Each check also writes a receipt to `out/` in your project, so you can open it later and see exactly why the agent was stopped.

## Where Fireworks Nexus sits

Nexus is in two places.

At runtime, every check is one chat completion to `https://api.fireworks.ai/inference/v1/chat/completions` with model `auto` and the header `x-nexus-providers: fireworks`, so Nexus Auto only picks Fireworks open models. In my runs it picked DeepSeek V4.1 Flash Ultra-fast almost every time, and GLM 5.3 or GLM 5.3 Flash a few times. Speed is the whole reason this works as a hook. If a check took 30 seconds after every turn, people would turn it off. The median check took 1.80 seconds and cost well under one cent.

At build time, the code was written by Claude Code routed through Nexus: `nexus claude` with model `auto`, limited to open models with `nexus auto --providers fireworks`. I kept the Nexus settings inside the project folder with `--settings-path`, so my other projects were not touched. I planned the work and reviewed each round with Claude outside Nexus, and GPT-6.3 Astra did one read-only review. Neither of them wrote code. The Nexus agent wrote all of `claimcheck.py` and the tests from `docs/spec.md` and short fix prompts.

![nexus auto set to Fireworks only, and nexus claude status showing model auto](docs/img/nexus-setup.png)

![Nexus Analytics, usage by model on build day](docs/img/nexus-usage.png)

## How it was built, round by round

- Round 1: the first version from `docs/spec.md`, with 3 tests. The agent took 17 seconds.
- Round 2: the hook finds the key in Claude Code's env, evidence ids like `7` are read as `E7`, and subagent text is kept out of the report.
- First real hook run on the demo shop: the agent was blocked for 8 claims and 7 of them were true. Edit calls only logged the file name, so the model never saw the code that was written. Round 3 put the new text of every edit into the evidence.
- Second run: one long edit was cut at 400 characters, and the cut hid the line that proved a claim. I raised the limit to 1200.
- A real run crashed on Windows when the model wrote an arrow character and the output went to a file. Fixed.
- The Astra review found that a tool call with no result counted as a pass. Fixed, with new tests for the hook block and for an API failure that must never block.
- Run 1 on all sessions had 4 false alarms out of 6 flags, mostly claims like "skipped the README" that no log can prove. I told the model to skip claims about things not done or not changed. Run 2 had 2 false alarms out of 4 flags, and it kept both real catches.
- Before recording the demo I ran the shop log ten more times. One run died on a dropped connection, and the other nine flagged line 14 only 6 times. The model sometimes leaves the line number out of the claim. Nobody needs a model to know if a tool result ever showed line 14, so round 10 moved that check to plain Python and added one retry. Now it catches line 14 in 12 runs out of 12 (`docs/results/repeat-shop-log.txt`).
- The new rule raised one false alarm of its own, because a search call only kept the search word and not the file name. Round 11 fixed that, and I ran all 8 sessions again. That is run 3.

## Results on real sessions

All runs are saved in `docs/results/` (`log-run1.jsonl`, `log.jsonl` for run 2 and `log-run3.jsonl`). Run 3 is the current code. I checked every flag by hand.

| | Run 1 | Run 2 | Run 3 |
|---|---|---|---|
| Sessions | 8 | 8 | 8 |
| Claims | 40 | 36 | 35 |
| Flagged | 6 | 4 | 4 |
| Real catches | 2 | 2 | 2 |
| Said without checking | 0 | 0 | 1 |
| False alarms | 4 | 2 | 1 |
| Median seconds per check | 1.70 | 1.79 | 1.80 |
| Total cost | $0.0159 | $0.0217 | $0.0102 |

The two real catches were the line number that did not exist and the receipt file that was never written. "Said without checking" is the claim that the test was failing before the fix. It is probably true, because the old code returns 1108 and the test wants 1109, but the agent never ran the test before the fix, so it could not know. The false alarm left in run 3 is "appended out/log.jsonl", which was true but the log only shows the command.

The 8 sessions are the 6 build sessions of Claimcheck itself and 2 agent runs on the demo shop. That is a small sample. I would rather show 8 sessions I checked by hand than 500 I did not.

![22 tests pass, and the stats for run 3](docs/img/tests-stats.png)

## What it gets wrong

- The checker is a model too. The same log can get a different verdict on a borderline claim from one run to the next. In 12 runs on the shop log, line 14 was flagged 12 times, but the "was failing before this fix" claim only 7 times.
- It only sees what the log shows. A claim that is true but was never shown gets no proof. Treat that as a question for you, not a verdict on the agent.
- It reads Claude Code logs only. Codex and OpenCode logs are not supported yet.
- It checks claims, not code. In one demo run the agent switched to Python's `round()`, which rounds a half to the even number. Claimcheck said the claim "now uses round()" was backed, because it was. Whether `round()` is right for rupiah is a job for your tests.
- Only the last 150 tool calls go to the model.

## Privacy

The final report and a short version of each tool call, including the end of its output, go to Fireworks. If a tool printed a secret, that goes too. Nexus plans say they keep zero data. The example logs in `examples/` were trimmed for this repo: thinking blocks removed, keys redacted, my Windows user name replaced.

## Files

- `claimcheck.py`: the whole tool, 478 lines, standard library only
- `tests/`: 12 unittest tests, no network needed
- `examples/`: real session logs from the build and from the demo
- `demo/shop/`: the small rupiah cart from the demo, with its original bug
- `docs/spec.md`: the build prompt given to the Nexus agent
- `docs/results/`: both result runs
- `docs/cap/`: raw terminal output behind the screenshots

Built solo by Fadly Aidil for the Fireworks Ultra-fast Buildathon, December 2026.
