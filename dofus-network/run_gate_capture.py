"""Run the regression gate and write failures to a deterministic file."""
import sys
import json
import logging

# Force all loggers to DEBUG to a file so FAIL lines are captured deterministically.
logging.basicConfig(
    level=logging.DEBUG,
    format='%(name)s: %(message)s',
    handlers=[logging.FileHandler('gate_full_capture.log', mode='w', encoding='utf-8')],
)

from agent import regression
checks, failures = regression.run()
result = {'checks': checks, 'failed': len(failures), 'failures': failures}
with open('gate_failures.json', 'w', encoding='utf-8') as f:
    json.dump(result, f, indent=2, ensure_ascii=False)
print('checks:', checks, 'failed:', len(failures))
