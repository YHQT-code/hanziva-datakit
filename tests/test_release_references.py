from pathlib import Path

import pytest

from scripts.sync_release_references import synchronize


def test_public_preview_remains_separate_from_development_version(tmp_path):
    root = Path(__file__).resolve().parents[1]
    (tmp_path / 'pyproject.toml').write_text(
        '[project]\nversion = "0.5.0.dev0"\n[tool.datakit]\npublic-preview-version = "0.4.0"\n', encoding='utf-8')
    for name in ('README.md', 'README.zh-CN.md'):
        (tmp_path / name).write_text((root / name).read_text(encoding='utf-8'), encoding='utf-8')
    trial_name = '.github/ISSUE_TEMPLATE/trial-feedback.yml'
    (tmp_path / trial_name).parent.mkdir(parents=True)
    (tmp_path / trial_name).write_text((root / trial_name).read_text(encoding='utf-8'), encoding='utf-8')
    synchronize(tmp_path, write=True)
    assert synchronize(tmp_path) == []
    assert '/releases/tag/v0.4.0' in (tmp_path / 'README.md').read_text(encoding='utf-8')
    assert '/releases/tag/v0.5.0.dev0' not in (tmp_path / 'README.md').read_text(encoding='utf-8')
    (tmp_path / 'pyproject.toml').write_text(
        '[project]\nversion = "0.5.0"\n[tool.datakit]\npublic-preview-version = "0.4.0"\n', encoding='utf-8')
    with pytest.raises(ValueError, match='release candidate must use the same'):
        synchronize(tmp_path)


def test_release_references_update_both_languages_without_touching_history(tmp_path):
    root = Path(__file__).resolve().parents[1]
    (tmp_path / 'pyproject.toml').write_text('[project]\nversion = "0.4.1"\n', encoding='utf-8')
    originals = {}
    historical = '\nHistorical example: v0.2.1 and hanziva_datakit-0.2.1-py3-none-any.whl\n'
    for name in ('README.md', 'README.zh-CN.md'):
        originals[name] = (root / name).read_text(encoding='utf-8') + historical
        (tmp_path / name).write_text(originals[name], encoding='utf-8')
    trial_name = '.github/ISSUE_TEMPLATE/trial-feedback.yml'
    (tmp_path / trial_name).parent.mkdir(parents=True)
    (tmp_path / trial_name).write_text((root / trial_name).read_text(encoding='utf-8'), encoding='utf-8')
    expected = ['README.md', 'README.zh-CN.md', trial_name]
    assert synchronize(tmp_path) == expected
    assert (tmp_path / 'README.md').read_text(encoding='utf-8') == originals['README.md']
    assert synchronize(tmp_path, write=True) == expected
    assert synchronize(tmp_path) == []
    for name in originals:
        text = (tmp_path / name).read_text(encoding='utf-8')
        assert '/releases/tag/v0.4.1' in text
        assert text.count('hanziva_datakit-0.4.1-py3-none-any.whl') == 4
        assert text.endswith(historical)
    trial = (tmp_path / trial_name).read_text(encoding='utf-8')
    assert trial.count('/blob/v0.4.1/docs/edge-case-walkthrough.md') == 2
    assert '[v0.4.1 seven-order walkthrough]' in trial and '[v0.4.1 七行订单教程]' in trial
    assert 'placeholder: v0.4.1' in trial and 'id: exercise-time' in trial


def test_release_reference_write_validates_both_documents_first(tmp_path):
    root = Path(__file__).resolve().parents[1]
    (tmp_path / 'pyproject.toml').write_text('[project]\nversion = "0.4.1"\n', encoding='utf-8')
    english = (root / 'README.md').read_text(encoding='utf-8')
    (tmp_path / 'README.md').write_text(english, encoding='utf-8')
    (tmp_path / 'README.zh-CN.md').write_text('Missing markers', encoding='utf-8')
    with pytest.raises(ValueError, match='markers'):
        synchronize(tmp_path, write=True)
    assert (tmp_path / 'README.md').read_text(encoding='utf-8') == english


def test_release_reference_write_validates_trial_before_updating_readmes(tmp_path):
    root = Path(__file__).resolve().parents[1]
    (tmp_path / 'pyproject.toml').write_text('[project]\nversion = "0.4.1"\n', encoding='utf-8')
    for name in ('README.md', 'README.zh-CN.md'):
        (tmp_path / name).write_text((root / name).read_text(encoding='utf-8'), encoding='utf-8')
    trial_name = '.github/ISSUE_TEMPLATE/trial-feedback.yml'
    (tmp_path / trial_name).parent.mkdir(parents=True)
    (tmp_path / trial_name).write_text('Missing trial markers', encoding='utf-8')
    with pytest.raises(ValueError, match='trial-reference markers'):
        synchronize(tmp_path, write=True)
    assert (tmp_path / 'README.md').read_text(encoding='utf-8') == (root / 'README.md').read_text(encoding='utf-8')
