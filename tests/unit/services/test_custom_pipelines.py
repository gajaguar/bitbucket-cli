from __future__ import annotations

import json
from typing import TYPE_CHECKING
from typing import Final

import httpx
import pytest
import respx
from bitbucket import NO_RETRY
from bitbucket import BitbucketClient
from bitbucket import ClientOptions

from bitbucket_unofficial_cli.runtime.errors import CliError
from bitbucket_unofficial_cli.runtime.exit_codes import ExitCode
from bitbucket_unofficial_cli.services.custom_pipelines import CustomPipeline
from bitbucket_unofficial_cli.services.custom_pipelines import Variable
from bitbucket_unofficial_cli.services.custom_pipelines import branch_names
from bitbucket_unofficial_cli.services.custom_pipelines import is_confirmed
from bitbucket_unofficial_cli.services.custom_pipelines import load_custom_pipelines
from bitbucket_unofficial_cli.services.custom_pipelines import parse_custom_pipelines
from bitbucket_unofficial_cli.services.custom_pipelines import run_custom_pipeline
from bitbucket_unofficial_cli.services.custom_pipelines import stop_pipeline
from tests.conftest import BASE_URL
from tests.unit.commands.support import REPOS
from tests.unit.commands.support import page

if TYPE_CHECKING:
    from bitbucket.repository import RepositoryClient

PIPELINES: Final = f"{REPOS}/widgets/pipelines"
WITH_ANCHORS: Final = """
definitions:
  variables: &env
    - name: ENVIRONMENT
      default: staging
      allowed-values: [staging, production]
  steps:
    - step: &deploy
        name: Deploy
        script: [./deploy.sh]
pipelines:
  default:
    - step: *deploy
  custom:
    deploy:
      - variables: *env
      - step: *deploy
    release:
      - variables:
          - name: VERSION
          - name: DRY_RUN
            default: true
      - step:
          <<: *deploy
          name: Release
    clean:
      - step: *deploy
"""


def _repository() -> RepositoryClient:
    client = BitbucketClient(access_token="tok", options=ClientOptions(base_url=BASE_URL, retry=NO_RETRY))
    return client.workspace("acme").repository("widgets")


def test_custom_pipelines_and_their_variables_resolve_anchors() -> None:
    # Arrange
    text = WITH_ANCHORS
    # Act
    found = parse_custom_pipelines(text)
    # Assert
    assert found == [
        CustomPipeline("deploy", [Variable("ENVIRONMENT", "staging", ["staging", "production"])]),
        CustomPipeline("release", [Variable("VERSION"), Variable("DRY_RUN", "true")]),
        CustomPipeline("clean"),
    ]


@pytest.mark.parametrize("text", ["", "pipelines:\n  default: []\n", "[1, 2]"])
def test_a_file_without_custom_pipelines_has_none(text: str) -> None:
    # Arrange
    source = text
    # Act
    found = parse_custom_pipelines(source)
    # Assert
    assert found == []


def test_a_broken_file_is_a_validation_error() -> None:
    # Arrange
    text = "pipelines: ["
    # Act
    with pytest.raises(CliError) as caught:
        parse_custom_pipelines(text)
    # Assert
    assert caught.value.exit_code == ExitCode.VALIDATION


@pytest.mark.parametrize(("typed", "expected"), [("deploy", True), (" deploy ", True), ("Deploy", False), ("", False)])
def test_only_the_exact_name_confirms(typed: str, expected: bool) -> None:
    # Arrange
    pipeline = "deploy"
    # Act
    confirmed = is_confirmed(typed, pipeline)
    # Assert
    assert confirmed is expected


@respx.mock
def test_the_pipelines_are_read_at_the_branch() -> None:
    # Arrange
    respx.get(f"{REPOS}/widgets/src/main/bitbucket-pipelines.yml").mock(
        return_value=httpx.Response(200, content=WITH_ANCHORS.encode())
    )
    respx.get(f"{REPOS}/widgets/refs/branches").mock(return_value=page([{"name": "main"}, {"name": "dev"}]))
    # Act
    pipelines = load_custom_pipelines(_repository(), "main")
    branches = branch_names(_repository())
    # Assert
    assert [pipeline.name for pipeline in pipelines] == ["deploy", "release", "clean"]
    assert branches == ["main", "dev"]


@respx.mock
def test_a_wrong_name_sends_no_request() -> None:
    # Arrange
    create = respx.post(PIPELINES).mock(return_value=httpx.Response(201, json={"uuid": "{p1}"}))
    # Act
    with pytest.raises(CliError) as caught:
        run_custom_pipeline(_repository(), "main", "deploy", {}, "release")
    # Assert
    assert caught.value.exit_code == ExitCode.USAGE
    assert not create.called


@respx.mock
def test_the_run_targets_the_custom_pipeline_with_its_variables() -> None:
    # Arrange
    create = respx.post(PIPELINES).mock(return_value=httpx.Response(201, json={"uuid": "{p1}", "build_number": 4}))
    # Act
    pipeline = run_custom_pipeline(_repository(), "main", "deploy", {"ENVIRONMENT": "production"}, "deploy")
    # Assert
    assert pipeline.build_number == 4
    assert json.loads(create.calls.last.request.content) == {
        "target": {
            "type": "pipeline_ref_target",
            "ref_type": "branch",
            "ref_name": "main",
            "selector": {"type": "custom", "pattern": "deploy"},
        },
        "variables": [{"key": "ENVIRONMENT", "value": "production"}],
    }


@respx.mock
def test_stop_asks_bitbucket_to_stop_the_run() -> None:
    # Arrange
    stop = respx.post(f"{PIPELINES}/{{p1}}/stopPipeline").mock(return_value=httpx.Response(204))
    # Act
    stop_pipeline(_repository(), "{p1}")
    # Assert
    assert stop.called
