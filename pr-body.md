## Summary
- **Voice:** add local voxd voice provider, recording shortcut, and playback-safe device switching
- **Image recognition:** use only explicit UIA Save As / saved-folder imports; never read media keys, decrypt the media cache, or take desktop screenshots
- **Risk governance:** image-save failures are logged with a reason and routed to a non-fabricating “没看清/阿巴阿巴” reply instead of guessing
- **Affinity:** add isolated per-account/per-group/per-sender goodwill scoring, conservative positive/negative rules, refusal behavior, and group-context addressing
- add build integration

## Validation
- Python test suite: 97 passed, 2 skipped (before this saved-image-only follow-up)
- Python compile/import checks passed
- .NET 10 voice worker build passed with 0 warnings and 0 errors

The implementation is based on the issue discussion and is ready for review.
