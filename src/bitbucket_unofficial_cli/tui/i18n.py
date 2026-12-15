import gettext
from typing import Final

_: Final = gettext.translation("bitbucket-unofficial-cli", fallback=True).gettext

__all__ = ["_"]
