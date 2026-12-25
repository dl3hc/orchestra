"""Read and write customer data."""
import json


def load(path="data/customers.json"):
    with open(path, encoding="utf-8") as file:
        return json.load(file)


def save(customers, path="data/customers.json"):
    with open(path, "w", encoding="utf-8") as file:
        json.dump(customers, file, ensure_ascii=False, indent=2)
        file.write("\n")
