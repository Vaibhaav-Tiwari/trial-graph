# Hosted demo (recorded answers)

The hosted demo is the same web UI served as static files. It answers from responses recorded from a running
TrialGraph server: no server, graph database or model key on the host, and no model spend. Each recorded answer
shows when it was recorded and from which commit. A question outside the recorded set gets no answer, only a message
with the repository link and the `make` commands to run TrialGraph locally.

```bash
make ui                                                     # or any running server
.venv/bin/python scripts/record_demo.py --url http://127.0.0.1:8000 --commit "$(git rev-parse HEAD)" [--with-check]
.venv/bin/python scripts/build_recorded.py                  # -> dist/
cd dist && vercel deploy --project trialgraph-demo --target=preview   # protected preview; always name the project
```

What is recorded (`scripts/record_demo.py`): `/query` for all 347 tier_a questions and the Ask examples; `/compare`
and its grade for every Compare link (examples, the Overview link, the Benchmark losses) and the showcase question;
`/trials` with each trial's snapshots at its amendment dates and current record, and the redlines from the first date
to each later one; the Protocol check preset (with `--with-check`, which reads the indication node); and the public
fields of `/health`. Responses that contain internal names are not saved. The script resumes: a second run asks only
for what is missing, and only at the same commit (another commit needs `--fresh`, which records everything again),
so the label's commit is true of every answer. Each entry stores the commit and time it was recorded, and its label shows them.

How it is served: `web/recorded.js`, added before `app.js` only in the build, answers the API paths from
`/_recorded/`. `/query/stream` returns 404, so the UI uses its non-streaming `/query` fallback. Sign-off (`/certify`)
returns 403 and says the demo stores nothing. The pages' report links are the repository's own files in `/reports/`.

Tests: `tests/e2e/test_recorded_demo.py` builds the site, serves it with no API server and runs every page at 1280
and 390 px wide: no 5xx, no console errors, no internal names on the page, no horizontal overflow.

Vercel note: the first deployment of a new project is assigned the production domain even with `--target=preview`.
Create the first one with `vercel deploy --prod --skip-domain` (no domain assigned), then use `--target=preview`.

Keep the Vercel project disconnected from git (`vercel git disconnect`). Linking from `dist/`, which sits inside the
repository, connects the project to the GitHub repo, and a connected project deploys the repository root (no site) on
every push to main, replacing the demo with a 404.
