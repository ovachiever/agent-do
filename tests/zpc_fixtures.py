"""Historical diary fixtures for read-surface tests; never call the retired writer."""
from datetime import date, timedelta
import hashlib
import json
from pathlib import Path
import subprocess


def seed_legacy(project, env, context, problem, solution, takeaway, *options, leased=False):
    tags = options[options.index('--tags') + 1].split(',') if '--tags' in options else []
    row = dict(date=date.today().isoformat(), context=context, problem=problem,
               solution=solution, takeaway=takeaway, tags=tags)
    if leased:
        row.update(category='workflow', lease_days=60, verified_at=date.today().isoformat(),
                   expires_at=(date.today() + timedelta(days=60)).isoformat())
    row['id'] = 'les-' + hashlib.sha256(json.dumps(row, sort_keys=True).encode()).hexdigest()[:6]
    path = project / '.zpc/memory/lessons.jsonl'
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open('a') as stream:
        stream.write(json.dumps(row) + '\n')
    index = Path(env['AGENT_DO_HOME']) / 'zpc/project-index.jsonl'
    index.parent.mkdir(parents=True, exist_ok=True)
    entries = [json.loads(line) for line in index.read_text().splitlines()] if index.exists() else []
    entries = [r for r in entries if r['project'] != str(project)]
    entries.append({'project': str(project), 'last_activity': row['date']})
    index.write_text(''.join(json.dumps(r) + '\n' for r in entries))
    return subprocess.CompletedProcess(['seed_legacy'], 0, f"Fixture [{row['id']}]\n", '')
