"""Canonical helper parity against the actual Python shared rounding unit."""
import json
import math
import os
from pathlib import Path
import subprocess
from app import nutrition_knowledge as knowledge


def test_shipped_canonical_nutrient_dependency_helpers():
    values = [0, 0.04, 0.08, 0.15, 0.25, 0.35, 0.45, 1.25, 2.5, 3.5, 101.05, 1e-300, 1e20]
    values += [math.nextafter(v, direction) for v in [0.15, 0.25, 2.5] for direction in [0, math.inf]]
    vectors = []
    for key in knowledge.NUTRIENT_KEYS:
        for value in values:
            record = knowledge.from_explicit_values({key: value})
            expected = knowledge.round_like_diary(record)[key]['value']
            vectors.append([key, value, expected])
    result = subprocess.run(['node', '--test', 'tests/assets/nutrition_canonical_dependencies_check.mjs'], env={**os.environ, 'CANONICAL_NUTRIENT_VECTORS': json.dumps(vectors)}, capture_output=True, text=True, timeout=30)
    if 'HEALTH_OS_DB' in os.environ:
        Path(os.environ['HEALTH_OS_DB']).parent.joinpath('canonical-node.log').write_text(result.stdout + result.stderr)
    assert result.returncode == 0, result.stdout + result.stderr


def test_existing_shared_nutrient_adapter_contract():
    result = subprocess.run(['node', '--test', 'tests/assets/nutrient_knowledge_check.mjs'], capture_output=True, text=True, timeout=30)
    if 'HEALTH_OS_DB' in os.environ:
        Path(os.environ['HEALTH_OS_DB']).parent.joinpath('adapter-node.log').write_text(result.stdout + result.stderr)
    assert result.returncode == 0, result.stdout + result.stderr



def test_canonical_workflow_invocation_needs_no_environment():
    env = {k: v for k, v in os.environ.items() if k != 'CANONICAL_NUTRIENT_VECTORS'}
    result = subprocess.run(['node', 'tests/assets/nutrition_canonical_dependencies_check.mjs'], env=env, capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, result.stdout + result.stderr
    assert 'tests 5' in result.stdout
    assert 'pass 5' in result.stdout
    assert 'fail 0' in result.stdout


def test_canonical_default_vectors_match_actual_backend():
    fixture = json.loads(Path('tests/assets/nutrition_canonical_vectors.json').read_text())
    values = [0, 0.04, 0.08, 0.15, 0.25, 0.35, 0.45, 1.25, 2.5, 3.5, 101.05, 1e-300, 1e20]
    values += [math.nextafter(v, direction) for v in [0.15, 0.25, 2.5] for direction in [0, math.inf]]
    expected = [[key, value, knowledge.round_like_diary(knowledge.from_explicit_values({key: value}))[key]['value']] for key in knowledge.NUTRIENT_KEYS for value in values]
    assert fixture == expected
    assert {row[0] for row in fixture} == set(knowledge.NUTRIENT_KEYS)


def test_canonical_explicit_malformed_vectors_are_not_defaulted():
    result = subprocess.run(['node', 'tests/assets/nutrition_canonical_dependencies_check.mjs'], env={**os.environ, 'CANONICAL_NUTRIENT_VECTORS': 'not-json'}, capture_output=True, text=True, timeout=30)
    assert result.returncode != 0
    assert 'SyntaxError' in result.stderr


def test_canonical_wrong_explicit_oracle_is_rejected():
    result = subprocess.run(['node', 'tests/assets/nutrition_canonical_dependencies_check.mjs'], env={**os.environ, 'CANONICAL_NUTRIENT_VECTORS': json.dumps([['calories', 0, 1]])}, capture_output=True, text=True, timeout=30)
    assert result.returncode != 0
    assert 'calories 0' in result.stdout
