# Your public Fulla

A separate Fulla that anyone can talk to on your website. Visitors can ask about you and your work, leave you a note, or ask for a meeting. It has none of your private life: no facts, calendar details, reminders, machines or soul. What it knows about you is a page you write and your site.

It talks to the site through [norns-chat](https://github.com/nornscode/norns-chat), an embeddable chat box with a small gateway in front of Norns. The gateway holds the limits: a daily budget, turns per visitor, Turnstile and rate limits.

## Turn it on

1. Write `data/public.md`: a few paragraphs about you, written to be shared with anyone. Everything in it may be repeated to a stranger.
2. Set the Fly secrets:

   ```bash
   fly secrets set FULLA_PUBLIC=1 FULLA_PUBLIC_SITE=https://mackeracher.com
   ```
3. For meetings, create a Cal.com event type (for example "Chat with Anson", 30 minutes), turn on **Requires confirmation**, and create an API key. Then:

   ```bash
   fly secrets set CALCOM_API_KEY=cal_live_… CALCOM_EVENT_TYPE_ID=123456
   ```
4. Point a norns-chat site at the `fulla-public` agent, with `fulla-meeting` as a side agent, so visitors see `● waiting on Anson` while a request waits on you (see norns-chat's `examples/sites.toml`).

## What reaches you

- **Notes.** "📬 A note from Sam (sam@example.com), left with Fulla on your site", followed by their words, marked as a stranger's. A visitor can leave at most 2, and all visitors together at most 10 a day (`FULLA_PUBLIC_NOTES_PER_VISITOR`, `FULLA_PUBLIC_NOTES_PER_DAY`).
- **Meeting requests.** A question with **Accept** and **Decline**. Accept confirms the booking in Cal.com, which sends the invite. Decline declines it. If you reply with a note instead of tapping, that declines too, and your note goes to the visitor as the reason. The request waits for as long as you take, across deploys. The visitor sees the outcome in their chat when they come back, and Cal.com emails them either way.

If you confirm or decline in Cal.com directly, tapping either button afterwards just reports what Cal.com already says.

## What it can't do

Read anything but your site, run errands, see your calendar's events (only free/busy, through Cal.com's slots), or send anything to a stranger except what Cal.com sends on your answer. It also never sees Norns runs: core's `list_runs` and `inspect_run` reach your whole tenant, so they are withheld, and a call to one that slips through is refused before Norns sees it.
