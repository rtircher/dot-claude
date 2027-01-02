---
name: approach-brief
description: >-
  One-screen brief of how a change will work, for the user to approve before it
  is built, then a recap of what was built against that same brief. Use before
  building any non-trivial change, even when the user only says "add X", and
  when that change is done. Triggers: "how are we going to approach this",
  "brief me on the change", "what did we actually build", "recap the change",
  "quiz me on this change". Not for a trivial fix, explaining code nobody is
  changing, the full design write-up (design-doc), implementation steps
  (writing-plans), or finding defects (adversarial-review).
---

# Approach Brief

The user has to be able to explain a change to a colleague without reading the
code. The brief gives them that before the build; the recap keeps it true after.

**Non-trivial** means the change alters behavior someone would notice, or there is
more than one reasonable way to build it. Skip the brief for anything smaller, for
fixes to review comments or CI on an open PR, and inside `autonomous-feature`,
which has its own checkpoints.

Specs and plans hold the detail for reviewers and implementers. When one needs the
user's approval, ask with the brief and link the document: one approval covers
both. In plan mode, the brief is the top of the plan you submit.

## Before: the brief

Read the code the change touches first, so **Today** describes what it does now,
not what its names suggest. If a step depends on something you have not confirmed
is possible, confirm it before posting. When you can't, mark it as a guess and say
what happens if it is wrong.

Use this shape:

> **Change:** Retry failed invoice emails automatically.
>
> **Today:** Invoice created → email sent inline → on failure, logged and lost.
> **After:** Invoice created → email job queued → worker sends → on failure, tries up to 3 times, then alerts.
>
> **How it works**
> 1. Creating an invoice queues a job instead of sending the email.
> 2. The existing worker picks up the job and sends it.
> 3. The job records the invoice ID, so a retry can't send twice.
>
> **Your call:** After the third failure, alert support or the customer? I'd pick support, because customers can't fix it.
>
> **Main risk:** If the worker is down, emails are delayed with no error shown.
>
> **Not changing:** Email content, invoice creation, other email types.

- **One screen, at most 5 steps.** If it does not fit, the change is probably too
  big: propose a split and brief the first piece.
- **Behavior, not code.** Say what happens, in short plain sentences. Name a file
  or function only when the user needs it to follow the point.
- **Today and After use the same shape,** so the difference is visible at a glance.
- **Your call holds only decisions that are the user's,** each with a
  recommendation and its reason. Settle the rest yourself. With none, drop the line.
- **Main risk is the one that matters most,** stated as what someone would see
  happen. Add a second only if it could change the user's decision.

Then stop and wait for approval. If the user changes the approach, repost the
corrected brief, so the approved version is always one complete piece.

Once approved, if the work has a spec or plan file, save the brief beside it as
`<that file's name>-brief.md`. Otherwise it stays in the chat.

## During: when the brief stops being true

Stop, repost the corrected brief, and get approval again if the approach turns out
to be wrong, a decision under Your call can't be built as the user decided, or
something under Not changing has to change. Never save these for the recap. Update
the saved brief too.

## After: the recap

Post it when the change is final, after any review fixes. Find the approved brief
in the chat or the `-brief.md` file, and check each line of it against everything
that changed since the branch left its base, including uncommitted and new files.
Do not rely on your memory of building it or on a subagent's report.

> **Built:** Failed invoice emails are now tried up to 3 times, then support is alerted.
>
> **Your call:** Alert support after the third failure. Done as you decided.
>
> **As planned:** Queueing the email (1), the worker sending it (2).
> **Changed:** Duplicate protection (3) stores the email ID, not the invoice ID, because one invoice can have several emails.
> **Not in the brief:** An alert when the worker is down.
>
> **Main risk now:** Emails are still delayed while the worker is down, but support is alerted.
>
> **Checked:** In tests, 3 failures sent one alert, and a crash right after sending did not send a second email. Not tried against the real mail provider.
>
> **Worth reading yourself:** `jobs/send_invoice_email.py:40`, the check that stops duplicates.

- **One screen, like the brief.** Name each step in a few words, so the user does
  not have to scroll back to the numbers.
- **Your call comes first after Built.** Say whether each decision was built the way
  the user decided. One that was not is a problem to raise, not a detail to list.
- **Changed and Not in the brief are the point of the recap.** Cover every
  difference the user or a colleague could notice, even when the new way is better
  and even if it takes more than one screen. Leave out internal details. Give the
  reason, or say you don't know it; never invent one. Drop either line when empty.
- **Checked says what was run and what was not.**
- **Worth reading yourself is at most 3 places,** where a mistake would hurt most.

With no approved brief to compare against, say so and post only Built, Today and
After (Today is the base version), Main risk now, Checked, and Worth reading
yourself.

## Explain-back, on request

When the user wants to check their understanding ("quiz me", "let me explain it
back"), have them describe the change in 2 or 3 sentences, or ask up to 3 questions
about its behavior ("what happens if this job runs twice?"). Correct only what is
wrong or missing.
