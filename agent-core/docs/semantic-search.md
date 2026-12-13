# Semantic search

Use plain `neumann search` for service names, exact RPC identifiers and
error codes. Add `--hybrid` when a question uses different terminology or a
different language from the wiki. This feature runs through the query skill
shipped with the editable installation. No new Python packages are required.

## What leaves the vault

Plain search, `related`, `reindex`, `lint` and trust checks stay offline.
Two commands opt in to the configured provider.

- `neumann embed` sends missing sections of published, stable, sourced pages.
  The first run can send the entire eligible wiki. Use it to prepare a large
  vault. It exits with an error if a batch fails. Running it again reuses
  completed batches.
- `neumann search "question" --hybrid` sends the question and fills any missing
  sections, even if you skipped `embed`. Adding `--source "<resource>"` restricts
  the direct search and section refresh to pages citing that exact resource.
  A source-only lookup with no query stays offline.

Sections include the title, heading context, summary or body, including any
inline code or URLs in that text. Source frontmatter, raw files, drafts, task
notes and learner data are excluded. Expired pages can still be embedded.
Freshness controls which results you see. The query skill sends data directly
to the chosen endpoint, without following redirects or using proxy environment
variables. Provider retention and access controls still apply.

## Choose an encoder

Put one `[embeddings]` table in your **user** configuration file
`$XDG_CONFIG_HOME/neumann/config.toml` (default `~/.config/neumann/config.toml`).
The vault path and deployment must both match the output of `neumann status --brief`.
Settings in the vault's shared `neumann.toml` cannot configure a provider.

For personal use, start [Ollama](https://docs.ollama.com/api/embed), run
`ollama pull qwen3-embedding:0.6b` and use this configuration.

```toml
[embeddings]
vault = "~/my-vault"
deployment = "personal"
endpoint = "http://127.0.0.1:11434/api/embed"
model = "qwen3-embedding:0.6b"
timeout = 60
```

For work, first check [work setup](work-setup.md) and confirm that the provider
is approved for wiki text and questions. Leave embeddings off if this is unclear.
The following placeholders describe an HTTPS service that accepts `model`,
`input` as a list of strings, and `encoding_format = "float"`, and returns
`data` entries with `index` and `embedding`. The other supported endpoint
format is Ollama's `/api/embed`. Plain HTTP is restricted to loopback.

```toml
[embeddings]
vault = "~/neumann-work"
deployment = "work"
endpoint = "https://router.example.invalid/v1/embeddings"
model = "approved-model-name"
api_key_env = "NEUMANN_EMBEDDING_TOKEN"
revision = "v1"
min_cosine = 0.35
timeout = 30
```

`api_key_env` names an environment variable containing a bearer token. Omit it
for an unauthenticated local encoder. Store no keys in the vault. `timeout` is
per request in seconds (1–300). Set `query_prefix` and `document_prefix` only
when your model requires them. The default cosine cutoff of 0.35 is a starting
point. Tune it against your own questions. Increasing it excludes more matches.

## How retrieval works

1. Split on Markdown headings outside fenced code. Include heading context
   and split long sections into at most 1,200 characters with 100 characters of
   overlap. Cache normalized float32 vectors by section content hash. A change
   to the model, endpoint, prefixes or revision requires fresh vectors. Bump
   `revision` if your provider changes model weights under the same name.
2. Score the eligible sections by exact cosine similarity and keep the best
   section per page. Recheck live trust for keyword and semantic candidates.
   `--all` also admits review leads. Retired and unsourced pages can appear
   via keyword search and graph edges only.
3. Preserve exact page IDs and titles. Otherwise sum `1 / (60 + rank)` across
   the keyword and vector rankings. Use the first 50 eligible pages from each
   ranking, or `--limit` if larger. Expand `--related N` from the fused list.
   Inspect `keyword_rank`, `semantic_rank` and `cosine` in JSON. Missing fields
   indicate that branch contributed no vote. Scores indicate relevance only.
4. If the encoder is unavailable or returns unusable vectors, the CLI warns on
   stderr and returns the normal keyword results. Use `neumann embed` to check
   configuration and populate missing vectors after resolving the problem.

Vectors are private, disposable data inside the same SQLite cache as full text.
Running `neumann reindex` clears them. The next hybrid request rebuilds them.
Vaults without their own Git directory use a temporary in-memory index and will
repeat embedding work across commands. Use a regular Git vault for persistence.

## Check an actual multilingual model

From `agent-core/`, with the model already available on localhost, run

```bash
NEUMANN_TEST_OLLAMA_MODEL=qwen3-embedding:0.6b uv run pytest -q tests/test_semantic.py -k live_multilingual
```

The opt-in test uses a temporary vault with four synthetic Chinese pages and
checks which page ranks first for two English questions. It disables the cutoff
to isolate ranking. The default test suite uses a loopback test double and
requires no model. For a real evaluation, compare the top five page IDs with
and without `--hybrid` for a fixed set of known-answer questions in your vault.
