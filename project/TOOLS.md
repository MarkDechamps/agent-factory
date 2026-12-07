# Project tools

Scripts in `project/tools/` that do mechanical work for free. Every worker prompt, brief and session start lists them,
so an agent knows them without reading this file. Before doing by hand what a row describes, run the script.

The retro adds a script (with a test) when the factory's call log shows the same hand work on several tickets
(`bin/factory tools candidates`). `Replaces` is a regex on the normalized command (paths → `<repo:name>`, `<notes>`,
`<factory>`; ticket keys → `<KEY>`; shas → `<sha>`; quoted text → `<s>`; `git -C <path>` → `git`). The factory uses it
to spot work done by hand that the tool would do (`bin/factory tools usage`). A tool unused on 10 tickets in a row is
proposed for removal.

| Script | What it does | Usage | Replaces |
|---|---|---|---|
