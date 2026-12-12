"""Compare native-lead decay windows on the recorded, seeded recurring-wake trace."""

import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from core.audio_engine import OutputLead
from core.tests.test_audio_awdl_floor import replay, trace, wake_stalls

rows = trace('udp-wifi-bursts.json.gz')
for seconds in (3., 4., 4.5, 4.7, 5., 30.):
    lead = OutputLead(.080, .110, base_lateness=.030, decay_seconds=seconds)
    result = replay(rows, lead=lead, stalls=wake_stalls(16000))
    print(json.dumps(dict(decay_seconds=seconds, glitch=result['glitch'],
        shed=result['stats']['shed'], holds=result['stats']['buffer_holds'],
        missing=result['stats']['missing'], expired=result['expired'],
        lead_grown=lead.grown, lead_shrunk=lead.shrunk)), flush=True)
