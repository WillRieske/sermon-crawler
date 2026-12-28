"""The adapters this tool ships with (extension spec section 4.2).

Dict order is the detection order ``sermons add`` uses: Loud WordPress, then Rock RMS (a
stand-in until M4), then podcast RSS (M5), which is the fallback.
"""

from sermon_crawler.sources import loud, rock
from sermon_crawler.sources.protocol import Adapter

ADAPTERS: dict[str, Adapter] = {adapter.name: adapter for adapter in (loud.ADAPTER, rock.ADAPTER)}
