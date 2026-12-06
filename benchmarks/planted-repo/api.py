import json


def parse_payload(body):
    data = json.loads(body)
    return data["items"]
