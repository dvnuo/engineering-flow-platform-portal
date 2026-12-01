from pathlib import Path



def _repo_root() -> Path:
    return Path(__file__).resolve().parents[1]


def _chat_ui_js_source() -> str:
    chat_ui_path = _repo_root() / "app" / "static" / "js" / "chat_ui.js"
    return chat_ui_path.read_text(encoding="utf-8")

def test_template_create_form_has_no_hardcoded_agent_repo_or_branch_defaults():
    html = Path("app/templates/app.html").read_text(encoding="utf-8")
    assert 'value="https://github.com/dvnuo/engineering-flow-platform"' not in html
    assert 'name="branch" placeholder="master"' not in html
    assert 'name="branch" placeholder="Configured default branch" value="master"' not in html


def test_chat_ui_no_longer_hardcodes_master_or_main_branch_fallbacks():
    js = _chat_ui_js_source()
    assert 'agent.branch || "master"' not in js
    assert "agent.branch || 'main'" not in js


def test_chat_ui_includes_agent_defaults_loading_and_application_helpers():
    js = _chat_ui_js_source()
    assert "agentDefaults" in js
    assert "loadAgentDefaults" in js
    assert "applyCreateAgentDefaults" in js


def test_skill_repo_ui_fields_and_payload_regression():
    html = Path("app/templates/app.html").read_text(encoding="utf-8")
    css = Path("app/static/css/app.css").read_text(encoding="utf-8")
    assert 'name="repo_url"' not in html
    assert 'name="branch"' not in html
    assert 'data-create-step-panel="name"' in html
    assert 'data-create-step-panel="runtime"' not in html
    # Connector settings are per member, so the wizard has no profile step.
    assert 'data-create-step-panel="profile"' not in html
    assert 'id="create-runtime-profile-select"' not in html
    assert 'data-create-step-panel="instructions"' in html
    assert 'data-create-step-panel="skills"' in html
    assert 'data-create-step-panel="review"' in html
    assert 'data-create-step-indicator="instructions"' in html
    assert "create-agent-step-index" in html
    assert "Personalization" not in html
    # The step is labelled "Behavior" and its fields "Behavior pack"; the
    # underlying step key stays "instructions".
    assert "Behavior pack repository" in html
    assert 'name="agent_settings_repo_url"' in html
    assert 'name="agent_settings_branch"' in html
    assert 'name="agent_settings_subdir"' not in html
    assert 'name="skill_repo_url"' in html
    assert 'name="skill_branch"' in html
    assert "Behavior pack repository" in html
    assert "Behavior pack branch" in html
    assert "Agent Settings Repository" not in html
    assert "Agent Settings Subdirectory" not in html
    assert "Skill pack repository" in html
    assert "Skill pack branch" in html
    assert "Open Runtime Profiles" not in html
    assert 'id="create-runtime-profile-open"' not in html
    assert "Manage connection profiles from the Connections section" not in html
    assert 'id="create-agent-settings-branch-select"' in html
    assert 'id="create-skill-branch-select"' in html
    assert "create-agent-settings-branch-list" not in html
    assert "create-skill-branch-list" not in html
    # There is one runtime: the wizards offer no engine to choose or to read.
    assert 't("Engine")' not in html
    assert 'name="runtime_type"' not in html
    assert "runtime-type" not in html
    assert "Tools Repository" not in html
    assert "Tools Branch" not in html

    js = _chat_ui_js_source()
    assert "updates.repo_url =" not in js
    assert "updates.branch =" not in js
    assert "updates.agent_settings_repo_url =" in js
    assert "updates.agent_settings_branch =" in js
    assert "updates.agent_settings_subdir =" not in js
    assert "updates.skill_repo_url =" in js
    assert "updates.skill_branch =" in js
    assert "agent_settings_repo_url: agentSettingsRepoUrl || null" in js
    assert "agent_settings_branch: agentSettingsBranch || null" in js
    assert "agent_settings_subdir: agentSettingsSubdir || null" not in js
    assert "skill_repo_url: repoUrl || null" in js
    assert "skill_branch: branch || null" in js
    assert '"instructions"' in js
    assert '"personalization"' not in js
    assert "populateBranchSelect" in js
    assert "populateBranchDatalist" not in js
    assert "create-runtime-profile-open" not in js
    assert "runtime_type" not in js
    assert "runtimeType" not in js
    assert "RuntimeType" not in js
    assert "runtime-type" not in css
    assert 'data-edit-step-panel="name"' in html
    assert 'data-edit-step-panel="runtime"' not in html
    assert 'data-edit-step-panel="profile"' not in html
    assert 'id="edit-runtime-profile-select"' not in html
    assert 'const CREATE_AGENT_STEPS = ["name", "instructions", "skills", "review"];' in js
    assert 'const EDIT_AGENT_STEPS = ["name", "instructions", "skills", "review"];' in js
    assert 'data-edit-step-panel="instructions"' in html
    assert 'data-edit-step-panel="skills"' in html
    assert 'data-edit-step-panel="review"' in html
    assert 'id="edit-agent-settings-branch-select"' in html
    assert 'id="edit-skill-branch-select"' in html
    # A row's badges: running, unread, shared. No engine badge.
    assert "const rowBadges = `${runtimeBadge}${unreadBadge}${sharedBadge}`;" in js
    assert "toolRepoSection" not in js
    assert 'image: defaults.image_repo + ":"' not in js
    assert "/api/skill-git-info" in js
    assert "empty string to clear" not in js
    assert "leave empty to use configured default" in html
    assert "leave empty to clear" not in html
    assert ".modal-card.create-agent-wizard-card" in css
    assert "min-width: min(800px, calc(100vw - 2rem));" in css
