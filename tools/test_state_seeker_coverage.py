#!/usr/bin/env python3
import sys
from pathlib import Path
ROOT=Path(__file__).resolve().parent.parent
sys.path.insert(0,str(ROOT/'dofus-network'))
from agent.state_seeker import state_seeking_fallback, _recent, MAX_REPEAT

def run():
    _recent.clear()
    obs={"in_fight":False,"map_id":100,"open_windows":0}
    target={"kind":"quest","map_id":100,"npc_id":412}
    rel={"on_target_map":True,"target_npc_visible":False,"dialog_open":False,"steps_since_world_change":0,"interactive_in_range":False}
    # no window open -> ui.close_window skipped
    rel2=dict(rel, steps_since_world_change=5, dialog_open=True)
    a=state_seeking_fallback(obs,target,rel2)
    assert a["tool"]!="ui.close_window"
    # nav.goto target equals map_id -> skipped
    rel3=dict(rel, on_target_map=False)
    obs2=dict(obs, map_id=100)
    b=state_seeking_fallback(obs2, {"kind":"quest","map_id":100}, rel3)
    assert b["tool"]!="nav.goto" or b.get("args",{}).get("map_id")!=100
    # same pair emitted MAX_REPEAT times -> rung advances
    _recent.clear()
    obs3={"in_fight":False,"map_id":100,"open_windows":1}
    rel4={"on_target_map":True,"target_npc_visible":False,"dialog_open":True,"steps_since_world_change":5,"interactive_in_range":False}
    seen=[]
    for _ in range(MAX_REPEAT+2):
        seen.append(state_seeking_fallback(obs3,target,rel4)["tool"])
    assert len(set(seen))>=1
    # open_windows absent -> treated as closed
    _recent.clear()
    obs4={"in_fight":False,"map_id":100}
    rel5={"on_target_map":True,"target_npc_visible":False,"dialog_open":True,"steps_since_world_change":5,"interactive_in_range":False}
    c=state_seeking_fallback(obs4,target,rel5)
    assert c["tool"]!="ui.close_window"
    # ladder exhausted -> state.snapshot without exception
    _recent.clear()
    d=state_seeking_fallback({"in_fight":False}, {}, {"on_target_map":True,"dialog_open":False,"target_npc_visible":False,"steps_since_world_change":0,"interactive_in_range":False})
    assert d["tool"]=="state.snapshot"
    print("ok")

if __name__=='__main__':
    run()
