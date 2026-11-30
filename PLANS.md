# Which plans earn a place

Read 2026-11-28, against the numbers in `data/plans.json` and the page it publishes. A dated
log of how each entry changed is in `decisions.md`; this file is the standing verdict, and it
is meant to be argued with.

## The test

A plan gets a **priced row** on the chart when it has three things:

1. **A ceiling in dollars** — credits, a per-model allowance, or a 5-hour and weekly cap. A
   plan whose limit is "one request at a time" or "a million tokens a day" has nothing to
   divide the fee by, so no per-token price exists.
2. **One price per model** — a model that charges more past a context threshold has two
   prices, and a one-price table cannot hold it.
3. **Numbers someone can check** — a public feed, an invoice, or a page that says the same
   thing twice. Everything else is hand-read and rots quietly.

It gets **admitted** to the menu only when a live run also clears the gates (speed, latency,
cache, tools, errors). A priced row with no measurement is a point with no gate behind it,
and the page says so on the point itself.

## The three that stay

| plan | why it stays | what it costs you to find out |
| --- | --- | --- |
| **Command Code GOAT** | the **widest table**: 74 priced models, $100 of allowance on DeepSeek V4.1 Flash, GLM-5.3 Flash and both Ling rows, $70 on GLM-5.3 and GLM-5.2. Its roster feed is public, so `audit` can check that every row is still sold — and it now owns both ends of the frontier | no measurement of the route, and every premium model capped at $10-20 |
| **OpenCode Go** | the **deepest single allowances**: GLM-5.3 at $200 (20× the fee) and Kimi K3.1 Pro at $60, which is the cheapest point above Terminal-Bench 57 at 0.049 a blended million | 22 chat models, and no measurement of the route |
| **OpenDesign Go** | the only one **measured and verified against an invoice**: 103 t/s, 2.26 s, 100% cache, and `verify` reproduces the billed price. It is no longer on the frontier - Command Code and OpenCode undercut it on DeepSeek by 1.7× - so what it buys you is the evidence, not the price | eleven Coding Plan models, no Top Model credit at all, and the tightest 5-hour window of the four |

On DeepSeek V4.1 Flash alone the three are now 0.00097 (Command Code and OpenCode, off-peak)
against 0.00161 (OpenDesign), and **the model is not what decides**. What decides is the route's
behaviour and what else you want to call.

## What does not get a row

Two things are asked of a provider that is not one of the three: it must publish a ceiling in
dollars and one price per model to be **priced**, and it must offer something the three do not,
at a price they do not beat, to be **named**. When neither holds, it leaves the page.

### Removed

| provider | what it was | why it went |
| --- | --- | --- |
| **OpenKodo Go** | $9.9 for $100 of usage and $25 in any 5 hours, three protocols on one key; until 2026-11-28 the cheapest top end anywhere, Claude Opus 5.5 at a $17 cap | the catalogue dropped every Claude model on 2026-11-30 and DeepSeek V4.1 Flash 1017 lost its off-peak half — 0.00096 to 0.00191 — so it won **none of the seven models** it shared with another plan and was the dearest of the four on the one it used to win. Its block is gone from `data/plans.json`; the numbers it held stay in `decisions.md` |
| **Surplus Intelligence** | an inference market: one base URL, the cheapest healthy seller, settlement per request | a $10 plan sells the same tokens for a tenth of what it quotes even at its best seller, and **284 of its 539 models had no seller at all**. Nothing it does is not done better by a subscription |

### Named, not priced

| provider | what it actually is | why it keeps a note |
| --- | --- | --- |
| **Coral Bricks** | **$9.99 a month for unlimited tokens** on DeepSeek V4.1 Flash, no meter and no cap — but the key takes **one request at a time**; it also sells per-token tiers | nothing else in the set sells unlimited, and for one serialized agent it is the cheapest thing that exists. Which tier you get is not published |
| **Experiential Labs** | flat plans with daily token buckets — Free 1M tokens a day, Pro $20, Max $200, Ultra $2,000 — on a router of 300 models | a free daily allowance is something none of the three offers, and the uncensored build measured here went paid on 26 November 2026 |
| **OpenGateway** | a gateway: prepaid credits, 114 models, "no monthly invoice and no subscription", and a public promotion feed — DeepSeek V4.1 Flash Eco at −90%, its UltraFast lane at −70% until 01:00Z | a pay-per-request burst in a faster serving lane is not something a $10 plan can sell. But at −90% its blended million is 0.0019 and the fast lane 0.0058, against 0.00097 on the cheapest plan: worth a key for a burst, never as a plan |

## How many sessions

No provider sells "sessions" — they meter requests and dollars — so a session has to be
defined before it can be counted. Here it is: **one long agentic session = 100 turns, each
turn a 36k-token context with 99% of it cached and 600 tokens of output.** At DeepSeek V4.1
Flash list rates that is $0.00052 a turn on OpenKodo, Command Code and OpenCode, and $0.00104
on OpenDesign, which bills the peak half of the schedule all day.

| plan | a turn | turns in a 5-hour window | sessions in a month | sessions in a 5-hour window |
| --- | --- | --- | --- | --- |
| OpenDesign Go | $0.00104 | 9,600 | 1,152 | 96 |
| OpenKodo Go | $0.00052 | 47,992 | 1,920 | 480 |
| Command Code GOAT | $0.00052 | 38,394 | 1,920 | 384 |
| OpenCode Go | $0.00052 | 38,394 | 1,920 | 384 |

Read the other way round: **30,000 sessions of 100 turns is three million turns**, about
$1,560 of list usage on the cheaper three and $3,126 on OpenDesign — fifteen to twenty-six
times what a $10 plan gives. **30,000 turns** is a different question: one 5-hour window on
OpenKodo covers it whole, and OpenDesign's covers a third.

What actually decides, in order:

1. **The 5-hour window bites long before the month does.** A month is thirty days; the window
   is what stops a long run on a Tuesday afternoon.
2. **Parallel agents divide the same window.** Two agents at once is half the turns each, and
   four is a quarter.
3. **The per-model cap** is the third limit on OpenKodo and Command Code, and it is the one
   that bites if you spend the month on one model.
4. **Shorter turns change everything.** At the 12k context the providers quote their own
   "requests per 5 hours" against, the same window holds three times as many turns — which is
   why their request counts look enormous next to a real session.

## The uncensored market

A chart circulating on 2026-11-28 ("Uncensored AI APIs", 22 providers, November 2026) plots what
**10,000 DeepSeek V4.1 Flash 1017 requests a month** cost against how many uncensored model
families each sells. Checked one by one:

- **19 of the 22 resolve**, and what they sell is mostly **per-token or prepaid credit**, not a
  plan: Unlid is "pay per token", Silk Compute "buy credits once, from $5, no renewal",
  unrestricted.sh "no subscription needed, and credit you buy does not expire", OpenUncensored
  "no account, no password, no subscription", UncensoredLabs sells $3-$200 credit packs.
- **The x-axis is a bill, not a subscription.** "From $5 a month" is $5 of tokens at that
  volume; the only two rows that looked like real monthly plans were Abliteration ($20/month
  Developer) and Lebrel ("pay per token, or a monthly plan for chat and agents"). Lutheos sells
  30-day crypto-funded credit packs from $99 with a 10-15% discount, which is a prepayment, not
  a subscription.
- **Two entries do not survive a lookup**: "Unquant AI $99 subscription" resolves to a
  financial-data MCP, and "Heabsy $15" to an AI consultancy, neither of them an uncensored
  model API. "Dagon Inference" did not resolve on any domain tried; Refuseless and Nodecode
  answer 403 to anything but a browser, so they exist but cannot be read.
- **None of them publishes a dollar ceiling, and none has been measured here.** They are
  resellers of abliterated open weights (DeepSeek, GLM, Kimi, MiniMax), and the price depends
  on the route, which is exactly what the 2026-11-24 rule keeps off the chart.

Verdict: a useful shopping list for a per-token uncensored route, and nothing a plan-table can
hold. If an uncensored model is the requirement, budget it as a spend at a fixed volume, the way
the chart does, and measure the route before trusting the number.

## What this means for one agent on DeepSeek V4.1 Flash

- **Pay for a subscription, not for tokens.** All the plans sell list usage at 6-20× the fee;
  a per-request rail sells it at list.
- **Command Code and OpenCode are the price**, and both are unmeasured. **OpenDesign is the
  evidence** — same shape, 1.7× the price, and the only number here checked against a bill.
- **OpenKodo no longer earns a slot**: no Claude, no off-peak on DeepSeek, and it wins nothing
  against the other three. Its free $10 of welcome usage is still the cheapest way to find out
  whether the route is any good: `python bench.py measure --provider open-kodo --model
  deepseek-v4.1-flash-1017 --tbench 38.48`.
- **Coral Bricks' $9.99 unlimited** is the cheapest possible answer if one serialized agent on
  one model is all you need — and the wrong answer the moment you want a second model or a
  second loop.
