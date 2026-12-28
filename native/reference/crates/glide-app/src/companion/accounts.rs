use super::*;
use glide_core::Uuid;

fn supports_accounts(kind: &ProviderKind) -> bool {
    kind.is_byok()
        || matches!(
            kind,
            ProviderKind::Antigravity | ProviderKind::Codex | ProviderKind::Claude
        )
}

impl CompanionState {
    pub(super) fn reset_session(&self) {
        if let Some(deps) = &self.deps {
            deps.new_session_signal.store(true, Ordering::SeqCst);
        }
    }

    fn reload_account(&mut self) {
        let cfg = &self.cfg_snapshot;
        self.model_edit = TextEdit::new(&cfg.model);
        let api = cfg.api();
        self.openai_key_edit = TextEdit::new(&api.openai_api_key);
        self.openai_url_edit = TextEdit::new(&api.openai_base_url);
        self.anthropic_key_edit = TextEdit::new(&api.anthropic_api_key);
        self.anthropic_url_edit = TextEdit::new(&api.anthropic_base_url);
        self.gemini_key_edit = TextEdit::new(&api.gemini_api_key);
        self.gemini_url_edit = TextEdit::new(&api.gemini_base_url);
        self.remove_confirm = false;
        self.signout_confirm = None;
        self.connection_note = None;
        self.byok_test_status = None;
        self.adding_account = None;
        self.commit_config(true);
    }

    pub(super) fn choose_account(&mut self, kind: ProviderKind, id: Option<Uuid>) {
        if self.connecting.is_some() {
            return;
        }
        let changed = self.cfg_snapshot.account_id(&kind) != id;
        let fallback = fallback_models(&kind)
            .first()
            .map(|m| m.id.clone())
            .unwrap_or_default();
        self.cfg_snapshot
            .select_account(kind.clone(), id, &fallback);
        self.reload_account();
        if changed {
            self.reset_session();
            self.refresh_account(&kind);
        } else if self
            .providers
            .iter()
            .any(|p| p.kind == kind && p.signed_in != Some(false))
        {
            self.prewarm_selected_provider();
        }
    }

    fn refresh_account(&mut self, kind: &ProviderKind) {
        if let Some(p) = self.providers.iter_mut().find(|p| &p.kind == kind) {
            p.signed_in = None;
            p.models = fallback_models(kind);
        }
        // A new account must be able to sign in without waiting for every
        // provider's model catalog to connect.
        self.trigger_provider_discovery(false);
    }

    fn create_account(&mut self) {
        let Some(kind) = self.adding_account.clone() else {
            return;
        };
        if !supports_accounts(&kind) || self.connecting.is_some() {
            return;
        }
        let model = if kind == self.cfg_snapshot.provider {
            self.cfg_snapshot.model.clone()
        } else {
            fallback_models(&kind)
                .first()
                .map(|m| m.id.clone())
                .unwrap_or_default()
        };
        if let Err(e) = self
            .cfg_snapshot
            .add_account(kind.clone(), &self.account_name.text, &model)
        {
            self.connection_note = Some(e.to_string());
            return;
        }
        self.account_name = TextEdit::new("");
        self.reload_account();
        self.reset_session();
        self.refresh_account(&kind);
        if kind.is_byok() {
            self.settings_page = 0;
            self.toast =
                Some("Set the endpoint, API key and model, then test the connection.".into());
        } else {
            self.connection_note =
                Some("Account added. Select Sign in to connect it in the provider window.".into());
        }
    }

    fn remove_account(&mut self) {
        let kind = self.cfg_snapshot.provider.clone();
        let Some(id) = self.cfg_snapshot.account_id(&kind) else {
            return;
        };
        if !self.remove_confirm {
            self.remove_confirm = true;
            self.connection_note = Some("Remove this entry? Sign out first to revoke CLI access. Local CLI files will remain.".into());
            return;
        }
        if let Some(deps) = &self.deps {
            let engine = deps.harness.providers.for_account(Some(id));
            let old = kind.clone();
            deps.runtime.spawn(async move {
                engine.disconnect(&old).await;
            });
        }
        self.cfg_snapshot.accounts.retain(|a| a.id != id);
        // Select the default before persisting, without saving the removed model as the default.
        if let Some((model, effort)) = self.cfg_snapshot.default_models.get(&kind).cloned() {
            self.cfg_snapshot.model = model;
            self.cfg_snapshot.reasoning_effort = effort;
        } else {
            self.cfg_snapshot.model = fallback_models(&kind)
                .first()
                .map(|m| m.id.clone())
                .unwrap_or_default();
        }
        self.reload_account();
        self.reset_session();
        self.refresh_account(&kind);
    }
}

pub(super) fn controls(s: &CompanionState, p: &ProviderStatus, k: &Kit, prefix: &str) -> El {
    let kind = p.kind.clone();
    let mut actions = row().gap(6.).items_center();
    let confirm = s.signout_confirm.as_ref() == Some(&kind);
    let busy = s.connecting.is_some() || s.live_status.running || s.test_running;
    if p.kind.is_byok() || p.signed_in != Some(true) || s.connecting.as_ref() == Some(&kind) {
        actions = actions.child(provider_button(s, p, k, prefix));
    }
    if p.installed && !kind.is_byok() && p.signed_in != Some(false) && s.connecting.is_none() {
        if confirm {
            actions = actions.child(
                Button::new("Cancel")
                    .variant(ButtonVariant::GhostMuted)
                    .on_press(|s: &mut CompanionState| {
                        s.signout_confirm = None;
                        s.connection_note = None;
                    })
                    .build(k)
                    .key(format!("{prefix}-cancel-{}", p.id)),
            );
        }
        actions = actions.child(
            Button::new(if confirm {
                "Confirm sign out"
            } else {
                "Sign out"
            })
            .variant(ButtonVariant::Neutral)
            .disabled(busy || s.discovering_providers)
            .on_press(move |s: &mut CompanionState| s.connect_provider(kind.clone(), true, true))
            .build(k)
            .key(format!("{prefix}-out-{}", p.id)),
        );
    }
    actions
}

pub(super) fn picker(s: &CompanionState, k: &Kit, kind: &ProviderKind, prefix: &str) -> El {
    let mut choices = row().items_center().flex_wrap().gap(6.);
    if !s.cfg_snapshot.accounts.iter().any(|a| &a.kind == kind) {
        return el();
    }
    let current = s.cfg_snapshot.account_id(kind);
    for (id, name) in std::iter::once((None, "Default")).chain(
        s.cfg_snapshot
            .accounts
            .iter()
            .filter(|a| &a.kind == kind)
            .map(|a| (Some(a.id), a.name.as_str())),
    ) {
        let pk = kind.clone();
        choices = choices.child(
            Button::new(name.to_owned())
                .variant(if id == current {
                    ButtonVariant::Contrast
                } else {
                    ButtonVariant::Neutral
                })
                .disabled(s.connecting.is_some() || s.live_status.running)
                .on_press(move |s: &mut CompanionState| s.choose_account(pk.clone(), id))
                .build(k)
                .key(format!("{prefix}-{}-{id:?}", kind.id())),
        );
    }
    choices
}

pub(super) fn panel(s: &CompanionState, k: &Kit) -> El {
    let busy = s.connecting.is_some() || s.live_status.running || s.test_running;
    let mut body = col().w_full().gap(10.);
    if let Some(selected) = &s.adding_account {
        let mut drivers = row().flex_wrap().gap(6.);
        for kind in ProviderKind::all().iter().filter(|k| supports_accounts(k)) {
            let pk = kind.clone();
            let name = if *kind == ProviderKind::OpenAiByok {
                "OpenAI compatible"
            } else {
                kind.display_name()
            };
            drivers = drivers.child(
                Button::new(name)
                    .variant(if selected == kind {
                        ButtonVariant::Contrast
                    } else {
                        ButtonVariant::Neutral
                    })
                    .on_press(move |s: &mut CompanionState| s.adding_account = Some(pk.clone()))
                    .build(k)
                    .key(format!("add-{}", kind.id())),
            );
        }
        body = body
            .child(drivers)
            .child(field_label(if selected.is_byok() {
                "Each connection has its own API key, endpoint and model."
            } else {
                "Sign in separately with the provider CLI. Your default login stays available."
            }))
            .child(
                row()
                    .w_full()
                    .gap(8.)
                    .items_center()
                    .child(
                        col().grow(1.).min_w(0.).child(
                            TextInput::new(&s.account_name)
                                .width(None)
                                .placeholder("Account name")
                                .on_edit(|s: &mut CompanionState| &mut s.account_name)
                                .build(k)
                                .label("Account name"),
                        ),
                    )
                    .child(
                        Button::new("Cancel")
                            .variant(ButtonVariant::GhostMuted)
                            .on_press(|s: &mut CompanionState| {
                                s.adding_account = None;
                                s.account_name = TextEdit::new("");
                            })
                            .build(k)
                            .key("cancel-account"),
                    )
                    .child(
                        Button::new("Add")
                            .variant(ButtonVariant::Contrast)
                            .disabled(busy)
                            .on_press(|s: &mut CompanionState| s.create_account())
                            .build(k)
                            .key("create-account"),
                    ),
            );
    } else {
        let mut header = row().w_full().items_center().gap(8.).child(
            text(s.cfg_snapshot.model_pill_label())
                .font(inter_style(14., 600.))
                .color(text_primary())
                .grow(1.)
                .truncate(),
        );
        if s.cfg_snapshot.account(&s.cfg_snapshot.provider).is_some() {
            if s.remove_confirm {
                header = header.child(
                    Button::new("Cancel")
                        .variant(ButtonVariant::GhostMuted)
                        .on_press(|s: &mut CompanionState| {
                            s.remove_confirm = false;
                            s.connection_note = None;
                        })
                        .build(k)
                        .key("keep-account"),
                );
            }
            header = header.child(
                Button::new(if s.remove_confirm {
                    "Confirm removal"
                } else {
                    "Remove"
                })
                .disabled(busy)
                .variant(ButtonVariant::Neutral)
                .on_press(|s: &mut CompanionState| s.remove_account())
                .build(k)
                .key("remove-account"),
            );
        }
        body = body.child(
            header.child(
                Button::new("+ Add provider")
                    .variant(ButtonVariant::Contrast)
                    .disabled(busy)
                    .on_press(|s: &mut CompanionState| {
                        let kind = &s.cfg_snapshot.provider;
                        s.adding_account = Some(if supports_accounts(kind) {
                            kind.clone()
                        } else {
                            ProviderKind::Codex
                        });
                        s.signout_confirm = None;
                        s.remove_confirm = false;
                        s.connection_note = None;
                    })
                    .build(k)
                    .key("add-provider"),
            ),
        );
        for kind in ProviderKind::all() {
            if s.cfg_snapshot.accounts.iter().any(|a| &a.kind == kind) {
                body = body.child(
                    row()
                        .items_center()
                        .gap(10.)
                        .child(
                            text(kind.short_name())
                                .w(100.)
                                .font(inter_style(12., 500.))
                                .color(text_muted()),
                        )
                        .child(picker(s, k, kind, "provider")),
                );
            }
        }
    }
    section_card("Accounts", body)
}
