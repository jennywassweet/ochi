# Libraries for extractors

Loaded into the page before an extractor that names them in its header, e.g. `// @require lib/Readability.js`.
Files here are not extractors themselves.

| file | from | license |
|---|---|---|
| `Readability.js`, `Readability-readerable.js` | [`@mozilla/readability`](https://github.com/mozilla/readability) 0.6.0 (npm), unmodified | Apache-2.0, see `LICENSE-readability.md` |
| `fetch-json.js` | ochi: `ochiFetchJson(url, site)`, JSON with the page's cookies or a readable error (login wall, block, rate limit) | MIT, as ochi |
