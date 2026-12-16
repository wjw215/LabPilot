"""Fresh synthetic tasks. Category labels are assertions only, never runtime inputs."""
from pathlib import Path
import json
import sys
from . import agent, suites

def main():
    out=Path(sys.argv[1])
    out.mkdir(parents=True,exist_ok=True)
    for row in suites.inputs('transfer'):
        path=out/(row['id']+'.json')
        if not path.exists():
            try:
                result=agent.run(row)
            except Exception as exc:
                print(row['id'],type(exc).__name__,flush=True)
                continue
            path.write_text(json.dumps(result,ensure_ascii=False,indent=2))
        result=json.loads(path.read_text())
        print(row['id'],result['critical'],result['problems'],result['tools'],flush=True)
    if not all((out/(row['id']+'.json')).is_file() for row in suites.inputs('transfer')):
        raise SystemExit('Missing results')

if __name__=='__main__':
    main()
