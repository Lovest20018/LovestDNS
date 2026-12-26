from pathlib import Path

import pytest
import yaml

WORKFLOWS = sorted((Path(__file__).resolve().parents[2] / '.github/workflows').glob('*.yml'))


@pytest.mark.parametrize('workflow', WORKFLOWS, ids=lambda path: path.name)
def test_github_workflow_is_valid_yaml(workflow):
    document = yaml.safe_load(workflow.read_text(encoding='utf-8'))
    assert isinstance(document, dict) and document.get('jobs')
