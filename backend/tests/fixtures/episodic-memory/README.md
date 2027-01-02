# What `episodic-memory search` prints

Sill's prompt hook reads the printed answer of the episodic-memory plugin's
`search` command (`backend/scripts/conversation_search.py`, `read_answer`).
These files hold that answer in the shape version 1.6.0 prints it, with
invented people, paths and sentences:

- `search-1.6.0-vector.txt`: a search by meaning. Each header ends in a match
  figure. The first result has a summary line before the quoted line, the
  second has none and its quoted line is cut at the plugin's 200 characters,
  and the third has a summary that is itself in quotation marks. Sill's
  reader takes the first two and leaves the third out: it will not choose
  between two lines that both begin a quotation.
- `search-1.6.0-text.txt`: a search by text alone (`--text`). The header has no
  match figure.
- `search-1.6.0-none.txt`: nothing found.

The plugin ends its answer with two empty lines, and the files keep them.
`backend/tests/test_conversation_search.py` reads all three.

Where the shape comes from. The plugin's formatter was read, with the
plugin's marker strings masked, and the plugin was run on invented
conversations in a scratch home. Both agree on what is here: a count line,
then for each result a numbered header, a summary if the plugin has a short
one, the first 200 characters of what was typed as one quoted line (line
breaks made spaces), and the `Lines` line. The formatter also has a `Tools:`
line between the quoted line and the `Lines` line, for an exchange that
carries the tools the assistant used. No result of a search in 1.6.0 carries
them and no run printed that line, so it is not in these files; the reader
accepts it where it would stand.

They are the printed shape only. Whether the plugin installed on a machine
still prints it is what `sill conversations check` tries.
