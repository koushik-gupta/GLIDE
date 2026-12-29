import json
import sys

for line in sys.stdin:
    try:
        result = dispatch(*json.loads(line))
        if isinstance(result, bytes):
            print('{"ok":null}')
            sys.stdout.buffer.write(result)
        else:
            print(json.dumps({"ok": result}))
    except Exception as error:
        print(json.dumps({"error": str(error)}))
