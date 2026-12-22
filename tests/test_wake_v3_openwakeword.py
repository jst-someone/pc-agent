"""Phase 3: bundled hey_onyx v3 openWakeWord engine (th0.6, k=3, 2s refractory)."""
import sys, types, unittest
import numpy as np
from assistant.config import AssistantSettings, config_from_dict
from assistant.voice.wake import OpenWakeWordEngine

class FakeModel:
    scores=[]
    def __init__(self, wakeword_model_paths=None, **kw): self.paths=wakeword_model_paths
    def predict(self, samples):
        assert len(samples)==1280, len(samples)
        return {"hey_onyx": FakeModel.scores.pop(0) if FakeModel.scores else 0.0}

def make(scores, clock=lambda: 100.0):
    FakeModel.scores=list(scores)
    fake=types.ModuleType("openwakeword"); fake.MODELS={}
    model_mod=types.ModuleType("openwakeword.model"); model_mod.Model=FakeModel
    sys.modules["openwakeword"]=fake; sys.modules["openwakeword.model"]=model_mod
    eng=OpenWakeWordEngine(wake_phrase="hey onyx", sensitivity=0.6, consecutive_frames=3, clock=clock)
    hits=[]; eng.start(hits.append); return eng,hits

FRAME=b"\x00\x00"*1280
class V3(unittest.TestCase):
    def test_defaults(self):
        c=AssistantSettings(); self.assertEqual(c.wake_engine,"openwakeword")
        self.assertEqual(c.wake_threshold,0.6); self.assertEqual(c.wake_consecutive_frames,3)
        self.assertFalse(c.enabled); self.assertFalse(c.wake_enabled)
        c2=config_from_dict({"assistant":{}}).assistant
        self.assertEqual((c2.wake_engine,c2.wake_threshold,c2.wake_consecutive_frames),("openwakeword",0.6,3))
    def test_bundled_model_resolves(self):
        eng,_=make([]); paths=eng._resolve_wakeword_models()
        self.assertTrue(paths[0].endswith("hey_onyx.onnx"),paths)
    def test_k3_required_isolated_frames_no_trigger(self):
        eng,hits=make([0.99,0.1,0.99,0.99,0.1,0.99])
        for _ in range(6): self.assertIsNone(eng.process_chunk(FRAME))
        self.assertEqual(hits,[])
    def test_k3_triggers_and_refractory(self):
        t=[100.0]; eng,hits=make([0.7,0.8,0.9, 0.9,0.9,0.9, 0.9,0.9,0.9],clock=lambda:t[0])
        self.assertIsNone(eng.process_chunk(FRAME)); self.assertIsNone(eng.process_chunk(FRAME))
        self.assertAlmostEqual(eng.process_chunk(FRAME),0.9)
        for _ in range(3): self.assertIsNone(eng.process_chunk(FRAME))  # refractory
        t[0]+=2.1
        eng.process_chunk(FRAME); eng.process_chunk(FRAME)
        self.assertIsNotNone(eng.process_chunk(FRAME)); self.assertEqual(len(hits),2)
    def test_partial_chunks_buffered_to_1280(self):
        eng,hits=make([0.9,0.9,0.9])
        self.assertIsNone(eng.process_chunk(FRAME[:1000]))
        self.assertIsNone(eng.process_chunk(FRAME[1000:]+FRAME))  # completes frame1+frame2
        self.assertIsNotNone(eng.process_chunk(FRAME))
    def test_stop_no_trigger(self):
        eng,hits=make([0.99]*3); eng.stop()
        self.assertIsNone(eng.process_chunk(FRAME)); self.assertEqual(hits,[])
if __name__=="__main__": unittest.main()
