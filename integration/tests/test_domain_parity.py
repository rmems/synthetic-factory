"""Compare eleven offline producer results with Factory 94f7a20a before extraction."""

import dataclasses
import hashlib
import json
import unittest

from pipelines.amc import load_catalog as context_catalog
from pipelines.brw import generate_window as browser_pairs
from pipelines.cei import catalog as ingest
from pipelines.cei import generate as csv_examples
from pipelines.maos import catalog as swarm
from pipelines.maos import generate as agents
from pipelines.msd import catalog as tools
from pipelines.msd import generate as tool_examples
from pipelines.rag import catalog as evidence
from pipelines.rag import generate as retrieval
from pipelines.saf import catalog as safety
from pipelines.saf import generate as decisions
from pipelines.srl.generate import generate_window as planning_episodes

from pipelines.acm import catalog as acm
from pipelines.evh import load_catalog as eval_catalog
from pipelines.pkg import catalog as releases
from pipelines.pkg import generate as operations


def samples():
    yield "synth-computer-use", browser_pairs(count=1)
    yield "synth-planning", planning_episodes(count=1)
    yield "synth-multiagent", agents.record(swarm.load_catalog().plants[0])
    yield "synth-ops", operations.episode(releases.load_catalog().plants[0])
    for name, catalog, emit in (
        ("synth-data-engineering", ingest, csv_examples.pair_records),
        ("synth-agent-safety", safety, decisions.pair_records),
        ("synth-evidence", evidence, retrieval.success_episode),
        ("synth-tool-use", tools, tool_examples.success_episode),
    ):
        loaded = catalog.load_catalog()
        yield name, emit(5045, loaded.plants[0], loaded.catalog_id)
    yield "synth-context", dataclasses.asdict(context_catalog())
    yield "synth-eval-quality", dataclasses.asdict(eval_catalog())
    yield "synth-repair", acm.load_catalog()


def fingerprint(value):
    payload = json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(payload.encode()).hexdigest()


EXPECTED = {
    "synth-agent-safety": "0de8581dd4802329a04dc7db03e69fc430ce9e2d9da0e3618bbfdc40a6fe6173",
    "synth-computer-use": "4a12675ee800c01fe5b34cd614d0b6c34b7edb2b517db7c55c56efb00fb87388",
    "synth-context": "a10afd9536313d5e87a60b33da4abe3513f5780bf4550aef2b91f7f17dd25d37",
    "synth-data-engineering": "7576c8638af2e4bd43cee40595071d54e1e9fde92ddfa6b9bf163ebe10083443",
    "synth-eval-quality": "7f839bd74cedd97770888300f90e84bc09b59e4b7cd1207484b275e0d6bf1b54",
    "synth-evidence": "84dc65347fe6d583ab727ac9b5ea1e46dc2e3eb04309bc5ec1b38cece5dbb88e",
    "synth-multiagent": "71854f7549e79452ac124986a096c3014e164e622f2c30674f026e0ce24f6013",
    "synth-ops": "b77ae0728c9083886cd5b011a0f365180614d699f58689fbc106251c5035dbf9",
    "synth-planning": "2d4827226ae7557231cf2976a77b0bd90cd16b71ee1396f584d56bc27571d719",
    "synth-repair": "db0f898c7d94dc5c694d6bd035445ac2bb06c374d5e47a6c8aac772b8afb0327",
    "synth-tool-use": "5697c73c540e9124d727d7afed3c107838e21815c44ee974aff2c7fcd4535105"
}


class HistoricalParity(unittest.TestCase):
    def test_each_domain_reproduces_its_original_output(self):
        self.assertEqual({repo: fingerprint(value) for repo, value in samples()}, EXPECTED)
