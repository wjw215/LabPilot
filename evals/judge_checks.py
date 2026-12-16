"""Small synthetic controls for rubric changes, not a human agreement benchmark."""
import json
import sys
from .judge import review
from .suites import inputs


def main():
    failures=0
    for case in inputs("judge_checks"):
        key=case.pop("id")
        expected=case.pop("expected")
        actual=review([case])
        ok=all(actual.get(k)==v for k,v in expected.items())
        print(json.dumps(dict(id=key,ok=ok,expected=expected,actual=actual),ensure_ascii=False),flush=True)
        failures+=not ok
    return int(bool(failures))


if __name__=="__main__":
    sys.exit(main())
