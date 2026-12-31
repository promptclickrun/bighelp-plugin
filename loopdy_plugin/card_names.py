"""Names shared by the app protocol and both tool declaration APIs."""

TOOLSET = "bighelp"

# Cards keep their original schema names on the wire, because app builds already
# on phones read them. Agents write the bighelp names; both are accepted.
_CARD_SCHEMAS = {"bighelp.generative_ui": "loopdy.generative_ui", "bighelp.card": "loopdy.card"}
GENERATIVE_UI_SCHEMA = "bighelp.generative_ui"
CARD_SCHEMA = "bighelp.card"


def card_input(payload):
    """An agent's card arguments, with the schema name the app reads."""
    if isinstance(payload, dict) and payload.get("schema") in _CARD_SCHEMAS:
        return {**payload, "schema": _CARD_SCHEMAS[payload["schema"]]}
    return payload
