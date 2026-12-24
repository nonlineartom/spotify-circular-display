"""Exercise Settings state decisions without a browser or real owner credentials."""

from pathlib import Path
import subprocess


OWNER = (Path(__file__).resolve().parents[1] / "static" / "owner.js").read_text(encoding="utf-8")


def run_owner_function(name, checks):
    start = OWNER.index(f"  function {name}(")
    end = OWNER.index("\n  }", start) + 4
    source = "const assert = require('node:assert/strict');\n" + OWNER[start:end] + "\n" + checks
    result = subprocess.run(["node", "-e", source], capture_output=True, text=True, check=False)
    assert result.returncode == 0, result.stderr


def test_confirmation_requires_a_matching_link_for_a_connected_listener():
    run_owner_function("pairingResult", """
      const link = {profile_epoch:'before', pairing_id:'request'};
      const connected = {profile_epoch:'after', account:{connected:true}};
      assert.equal(pairingResult(link, {profile_epoch:'before'}), 'waiting');
      assert.equal(pairingResult(link, connected), 'changed');
      assert.equal(pairingResult(link, {...connected,last_linked_pairing_id:'another'}), 'changed');
      assert.equal(pairingResult(link, {profile_epoch:'after',last_linked_pairing_id:'request'}), 'changed');
      assert.equal(pairingResult(link, {...connected,last_linked_pairing_id:'request'}), 'linked');
      assert.equal(pairingResult({profile_epoch:'before'}, connected), 'changed');
    """)


def test_lighting_draft_preserves_tuning_and_resets_when_edits_are_reversed():
    run_owner_function("hasLightingChanges", """
      const light = {host:'desk.local',name:'Desk',brightness:.72256,reverse:true,gamma:1.6,
                     phase_offset:-.25,pixel_count:42};
      const saved = {enabled:true,devices:[light],revision:'one'};
      assert.equal(hasLightingChanges(saved, false, [light]), true);
      assert.equal(hasLightingChanges(saved, true, [{...light}]), false);
      assert.equal(hasLightingChanges(saved, false, []), true);
      assert.equal(hasLightingChanges(saved, true, [light, {...light,host:'lamp.local'}]), true);
      for (const key of Object.keys(light)) {
        assert.equal(hasLightingChanges(saved, true, [{...light,[key]:null}]), true, key);
      }
      assert.equal(hasLightingChanges({enabled:false,devices:[]},false,[]), false);
    """)
