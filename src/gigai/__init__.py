"""GigAI's contract-first alpha package."""

import os

# pydantic's plugin loader scans every installed distribution's entry points unguarded, so one malformed
# third-party dist would take `gigai` down the moment gigai-core creates its first model. gigai uses no
# pydantic plugins; setdefault so an explicit user setting wins.
os.environ.setdefault("PYDANTIC_DISABLE_PLUGINS", "__all__")
