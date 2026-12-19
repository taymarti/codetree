One more feature -- my tasks often originate on the list I want them to be exported to in OneNote once they're finished; however, over their life they get moved from list to list based on what the next actions are.  Instead of having to move them one last time to their completion list, I want to maintain an exta metadata field 'originalList' and use that for the basis of the OneNote section matching for on-completion export.

---

grounding_watcher.py: the initial/fresh OneNote fetch is slow -- Graph throttles
OneNote's API more aggressively than To-Do's (429s even on plain metadata
listing calls, not just content fetches), and the traversal is fully
sequential (one request at a time), unlike the To-Do side's 12-worker thread
pool. For ~315 pages that's easily several minutes, most of it spent in
retry-backoff waits. Only matters for a fresh/first-ever grab -- steady-state
cycles only re-fetch pages whose lastModifiedDateTime actually changed.

Two ways to speed it up, not yet implemented:
- Proactive pacing: a small fixed delay between requests to stay under
  Graph's rate ceiling *before* hitting 429s, instead of reacting after the
  fact via retry.
- Careful concurrency: parallelize page fetches like the To-Do side does,
  but coordinated (e.g. a shared rate limiter) so it doesn't just trip the
  throttle faster with more simultaneous requests.