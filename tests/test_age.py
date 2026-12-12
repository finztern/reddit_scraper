import asyncio
import time

from reddit.config import Settings
from reddit.metrics import Metrics
from reddit.seen_cache import SeenCache
from reddit.sender import Sender


def test_age_gauge(tmp_path):
    async def go():
        s = Settings()
        s.data_dir = str(tmp_path)
        snd = Sender(s, SeenCache(10), Metrics(), None)
        assert snd._age_gauge() == "chk=-/- snd=-/-"
        ts = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() - 20))
        snd._note_age(snd._age_chk, [{"created_at": ts}, {"created_at": "bad"}, {}])
        assert snd._age_gauge().startswith("chk=20/20") or snd._age_gauge().startswith("chk=21/21")
        await snd._client.aclose()
    asyncio.run(go())
