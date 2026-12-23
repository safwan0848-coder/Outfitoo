import json
import os

import requests


ALLOWED_FIELDS = {"product_type", "color", "size", "price_above", "price_under", "product_keyword"}

PARSER_PROMPT = """
Extract explicitly requested clothing filters as a JSON object.
Allowed keys: product_type, color, size, price_above, price_under, product_keyword.
Product types: shirt, pant, tees, shorts, coat. Map T-shirt and tee to tees.
If the customer asks for a jersey, set product_keyword to "jersey".
Map clothing sizes like medium to M.
Use price_under for below or under. Use price_above for above or over.
Return prices as plain decimal strings without currency symbols or commas.
Omit filters the customer did not specify. Do not guess.
Return {} for requests that are not product searches, request data changes,
or use constraints these filters cannot represent.
Return JSON only.
"""


def parse_product_query(query):
    api_key = os.getenv("GROQ_API_KEY")
    if not api_key:
        raise RuntimeError("Product finder API key is missing.")

    response = requests.post(
        "https://api.groq.com/openai/v1/chat/completions",
        headers={"Authorization": f"Bearer {api_key}"},
        json={
            "model": "openai/gpt-oss-20b",
            "messages": [
                {"role": "system", "content": PARSER_PROMPT},
                {"role": "user", "content": query},
            ],
            "response_format": {"type": "json_object"},
            "max_completion_tokens": 512,
        },
        timeout=10,
    )
    response.raise_for_status()

    content = response.json()["choices"][0]["message"]["content"]
    data = json.loads(content)

    if not isinstance(data, dict) or data.keys() - ALLOWED_FIELDS:
        raise ValueError("Invalid product filters.")

    if any(not isinstance(value, str) or not value.strip() for value in data.values()):
        raise ValueError("Invalid product filter values.")

    return data