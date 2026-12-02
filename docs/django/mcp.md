# Setting up search with an assistant (MCP)

django-sift includes an [MCP](https://modelcontextprotocol.io) server, so an assistant such as Claude Code can help set up search on your project. It can look at the indexes and what the documents contain, try analyzers on real text and run searches. If you allow it, it can also change the configuration the [admin](admin.md) edits.

```sh
pip install "django-sift[mcp]"
python manage.py sift_mcp             # reads only
python manage.py sift_mcp --write     # may change fields, added fields and analyzers
python manage.py sift_mcp --write --allow-rebuild   # may also set up, update and rebuild indexes
```

It talks over stdio, so the assistant starts it. For Claude Code, from the project's directory:

```sh
claude mcp add sift -- python manage.py sift_mcp --write
```

Or add it to the project's `.mcp.json`:

```json
{
  "mcpServers": {
    "sift": {"command": "python", "args": ["manage.py", "sift_mcp", "--write"]}
  }
}
```

Then ask for things like "product codes should match without the dashes", "make the colour attribute a facet" or "why doesn't 'running shoe' find anything?".

## Tools

| Tool | Does | Needs |
|---|---|---|
| `list_indexes` | every index, its backends, document counts and pending changes | |
| `describe_index` | the effective fields: types, flags, labels, languages, analyzers, and whether each comes from the code, the admin or an added field; drift between the two | |
| `sample_attributes` | the keys an index's attribute sources find on its documents, with examples, a guessed type, and whether a field already reads each | |
| `list_analyzers` | tokenizers and steps with what each does, the built-in analyzers with what they're good for and an example, and yours | |
| `try_analyzer` | text, and a search, through an analyzer on a real engine: the tokens after each step, whether the search finds the text, and which tokens are missing. Takes an analyzer's name, or steps to try without saving | a backend with custom analysis |
| `search` | a search as the admin's sandbox runs it: text, form values (facets, ranges, sort) and filter lines; hits with their documents, and facets | |
| `configure_field` | change some of a field's settings, leaving the rest; `"default"` or `""` go back to the code's | `--write` |
| `add_field`, `remove_added_field` | add a field read from an attribute source, or remove one | `--write` |
| `save_analyzer` | create or replace an analyzer of your own | `--write` |
| `run_index_job` | set up, update or rebuild an index on a backend, as the admin's buttons do | `--allow-rebuild` |

## What to expect

- **It changes what the admin changes.** Changes are written to the same rows as the admin's Fields tab and Analyzers pages, through the same code, so they show up there and can be undone there. It never edits your code.
- **Saving doesn't touch the engines.** Changes to analyzers, languages and added fields need a rebuild, and `describe_index` lists them as pending, as the admin's index page does. Labels, facets and form order apply at once. Rebuilding is a separate permission (`--allow-rebuild`) because it reindexes everything.
- **Clearing is left out.** No tool removes documents from an engine.
- **It runs locally, as you.** The server has the database access the project's settings give it. Run it against a development or staging database, or leave out `--write` to explore production safely.
