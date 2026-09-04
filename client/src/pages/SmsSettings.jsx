import { useState, useEffect, useMemo, useCallback, useRef } from 'react';
import { useAuth } from '../context/AuthContext';
import { LoadingState, ErrorState, EmptyState } from '../components/ui';

const API_BASE = '/api/v1';

const defaultBusinessHours = {
  monday: { start: '09:00', end: '17:00', closed: false },
  tuesday: { start: '09:00', end: '17:00', closed: false },
  wednesday: { start: '09:00', end: '17:00', closed: false },
  thursday: { start: '09:00', end: '17:00', closed: false },
  friday: { start: '09:00', end: '17:00', closed: false },
  saturday: { start: '', end: '', closed: true },
  sunday: { start: '', end: '', closed: true },
};

const dayLabels = [
  { key: 'monday', label: 'Mon', fullLabel: 'Monday' },
  { key: 'tuesday', label: 'Tue', fullLabel: 'Tuesday' },
  { key: 'wednesday', label: 'Wed', fullLabel: 'Wednesday' },
  { key: 'thursday', label: 'Thu', fullLabel: 'Thursday' },
  { key: 'friday', label: 'Fri', fullLabel: 'Friday' },
  { key: 'saturday', label: 'Sat', fullLabel: 'Saturday' },
  { key: 'sunday', label: 'Sun', fullLabel: 'Sunday' },
];

const normalizeBusinessHours = (hours) => {
  if (!hours) return defaultBusinessHours;
  const normalized = {};
  for (const day of dayLabels) {
    const dayData = hours[day.key] || {};
    const isClosed = dayData.closed === true || (!dayData.start && !dayData.end);
    normalized[day.key] = {
      start: dayData.start || '09:00',
      end: dayData.end || '17:00',
      closed: isClosed,
    };
  }
  return normalized;
};

export default function SmsSettings() {
  const { token, user, selectedTenantId } = useAuth();
  const [settings, setSettings] = useState({
    is_enabled: false,
    phone_number: null,
    auto_reply_enabled: false,
    auto_reply_message: '',
    initial_outreach_message: "Hi! Thanks for reaching out. I'm an AI assistant and happy to help answer your questions. What can I help you with today?",
    business_hours_enabled: false,
    timezone: 'America/Chicago',
    business_hours: defaultBusinessHours,
    followup_enabled: false,
    followup_delay_minutes: 5,
    followup_sources: ['email'],
    followup_initial_message: '',
    // Lead notification settings
    lead_notification_enabled: false,
    lead_notification_phone: '',
    lead_notification_channels: ['sms', 'chat', 'voice', 'email'],
    lead_notification_quiet_hours_enabled: true,
  });
  const [originalSettings, setOriginalSettings] = useState(null);
  const [phoneNumberDraft, setPhoneNumberDraft] = useState('');
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState(null);
  const [saving, setSaving] = useState(false);
  const [toast, setToast] = useState(null);

  // Subject-specific SMS templates for email leads
  const [newTemplateSubject, setNewTemplateSubject] = useState('');
  const [newTemplateMessage, setNewTemplateMessage] = useState('');
  const [newTemplateDelay, setNewTemplateDelay] = useState(5);
  const [editingTemplate, setEditingTemplate] = useState(null);
  const templateSubjectInputRef = useRef(null);

  const isDirty = useMemo(() => {
    if (!originalSettings) return false;
    const settingsChanged = JSON.stringify(settings) !== JSON.stringify(originalSettings);
    const phoneChanged = user?.is_global_admin && phoneNumberDraft !== (originalSettings?.phone_number || '');
    return settingsChanged || phoneChanged;
  }, [settings, originalSettings, phoneNumberDraft, user?.is_global_admin]);

  const showToast = useCallback((message, type = 'success') => {
    setToast({ message, type });
    setTimeout(() => setToast(null), 3000);
  }, []);

  useEffect(() => {
    fetchSettings();
  }, [token, selectedTenantId]);

  const fetchSettings = async () => {
    setLoading(true);
    setError(null);
    try {
      const headers = { 'Authorization': `Bearer ${token}` };
      if (user?.is_global_admin && selectedTenantId) {
        headers['X-Tenant-Id'] = selectedTenantId.toString();
      }
      const response = await fetch(`${API_BASE}/sms/settings`, { headers });
      if (response.ok) {
        const data = await response.json();
        const normalizedSettings = {
          ...data,
          business_hours: normalizeBusinessHours(data.business_hours),
        };
        setSettings(normalizedSettings);
        setOriginalSettings(JSON.parse(JSON.stringify(normalizedSettings)));
        setPhoneNumberDraft(data.phone_number || '');
      } else if (response.status === 404) {
        const defaultState = {
          is_enabled: false,
          phone_number: null,
          auto_reply_enabled: false,
          auto_reply_message: '',
          initial_outreach_message: "Hi! Thanks for reaching out. I'm an AI assistant and happy to help answer your questions. What can I help you with today?",
          business_hours_enabled: false,
          timezone: 'America/Chicago',
          business_hours: defaultBusinessHours,
          followup_enabled: false,
          followup_delay_minutes: 5,
          followup_sources: ['email'],
          followup_initial_message: '',
          lead_notification_enabled: false,
          lead_notification_phone: '',
          lead_notification_channels: ['sms', 'chat', 'voice', 'email'],
          lead_notification_quiet_hours_enabled: true,
        };
        setSettings(defaultState);
        setOriginalSettings(JSON.parse(JSON.stringify(defaultState)));
        setPhoneNumberDraft('');
      } else {
        const errorData = await response.json().catch(() => ({}));
        setError(errorData.detail || 'Failed to load SMS settings');
      }
    } catch (err) {
      if (err.message?.includes('Not Found') || err.message?.includes('not found')) {
        const defaultState = {
          is_enabled: false,
          phone_number: null,
          auto_reply_enabled: false,
          auto_reply_message: '',
          initial_outreach_message: "Hi! Thanks for reaching out...",
          business_hours_enabled: false,
          timezone: 'America/Chicago',
          business_hours: defaultBusinessHours,
          followup_enabled: false,
          followup_delay_minutes: 5,
          followup_sources: ['email'],
          followup_initial_message: '',
          lead_notification_enabled: false,
          lead_notification_phone: '',
          lead_notification_channels: ['sms', 'chat', 'voice', 'email'],
          lead_notification_quiet_hours_enabled: true,
        };
        setSettings(defaultState);
        setOriginalSettings(JSON.parse(JSON.stringify(defaultState)));
        setPhoneNumberDraft('');
      } else {
        setError(err.message || 'Failed to load SMS settings');
      }
    } finally {
      setLoading(false);
    }
  };

  const saveSettings = async () => {
    setSaving(true);
    try {
      const headers = {
        'Authorization': `Bearer ${token}`,
        'Content-Type': 'application/json',
      };
      if (user?.is_global_admin && selectedTenantId) {
        headers['X-Tenant-Id'] = selectedTenantId.toString();
      }

      // Convert business_hours back to API format (without closed, use empty strings)
      const apiBusinessHours = {};
      for (const day of dayLabels) {
        const dayData = settings.business_hours[day.key];
        apiBusinessHours[day.key] = {
          start: dayData.closed ? '' : dayData.start,
          end: dayData.closed ? '' : dayData.end,
        };
      }

      const payload = {
        is_enabled: settings.is_enabled,
        auto_reply_enabled: settings.auto_reply_enabled,
        auto_reply_message: settings.auto_reply_message,
        initial_outreach_message: settings.initial_outreach_message,
        business_hours_enabled: settings.business_hours_enabled,
        timezone: settings.timezone,
        business_hours: apiBusinessHours,
        followup_enabled: settings.followup_enabled,
        followup_delay_minutes: settings.followup_delay_minutes,
        followup_sources: ['email'], // Email follow-up only
        followup_initial_message: settings.followup_initial_message,
        // Preserve subject templates configured in Email Settings
        followup_subject_templates: settings.followup_subject_templates,
        // Lead notification settings
        lead_notification_enabled: settings.lead_notification_enabled,
        lead_notification_phone: settings.lead_notification_phone || null,
        lead_notification_channels: settings.lead_notification_channels,
        lead_notification_quiet_hours_enabled: settings.lead_notification_quiet_hours_enabled,
      };

      // Include phone_number only if admin and it has changed
      if (user?.is_global_admin && phoneNumberDraft !== (originalSettings?.phone_number || '')) {
        payload.phone_number = phoneNumberDraft || null;
      }

      const response = await fetch(`${API_BASE}/sms/settings`, {
        method: 'PUT',
        headers,
        body: JSON.stringify(payload),
      });

      if (response.ok) {
        const data = await response.json();
        const normalizedSettings = {
          ...data,
          business_hours: normalizeBusinessHours(data.business_hours),
        };
        setSettings(normalizedSettings);
        setOriginalSettings(JSON.parse(JSON.stringify(normalizedSettings)));
        setPhoneNumberDraft(data.phone_number || '');
        showToast('Settings saved successfully');
      } else {
        const errorData = await response.json();
        showToast(errorData.detail || 'Failed to save settings', 'error');
      }
    } catch {
      showToast('Network error. Please try again.', 'error');
    } finally {
      setSaving(false);
    }
  };

  const handleCancel = () => {
    if (originalSettings) {
      setSettings(JSON.parse(JSON.stringify(originalSettings)));
      setPhoneNumberDraft(originalSettings.phone_number || '');
    }
  };

  const updateSetting = (key, value) => {
    setSettings(prev => ({ ...prev, [key]: value }));
  };

  // Helper to get message from template (handles both old string format and new object format)
  const getTemplateMessage = (templateData) => {
    if (typeof templateData === 'string') return templateData;
    return templateData?.message || '';
  };

  // Helper to get delay from template
  const getTemplateDelay = (templateData) => {
    if (typeof templateData === 'string') return settings.followup_delay_minutes;
    return templateData?.delay_minutes ?? settings.followup_delay_minutes;
  };

  const handleAddTemplate = () => {
    const subject = newTemplateSubject.trim();
    const message = newTemplateMessage.trim();
    if (subject && message) {
      const newTemplates = {
        ...(settings.followup_subject_templates || {}),
        [subject]: { message, delay_minutes: newTemplateDelay },
      };
      updateSetting('followup_subject_templates', newTemplates);
      setNewTemplateSubject('');
      setNewTemplateMessage('');
      setNewTemplateDelay(5);
      setTimeout(() => templateSubjectInputRef.current?.focus(), 0);
    }
  };

  const handleRemoveTemplate = (subject) => {
    const updated = { ...(settings.followup_subject_templates || {}) };
    delete updated[subject];
    updateSetting('followup_subject_templates', Object.keys(updated).length > 0 ? updated : null);
  };

  const handleEditTemplate = (subject) => {
    setEditingTemplate(subject);
    setNewTemplateSubject(subject);
    setNewTemplateMessage(getTemplateMessage(settings.followup_subject_templates[subject]));
    setNewTemplateDelay(getTemplateDelay(settings.followup_subject_templates[subject]));
  };

  const handleSaveEditTemplate = () => {
    const subject = newTemplateSubject.trim();
    const message = newTemplateMessage.trim();
    if (subject && message) {
      const updated = { ...(settings.followup_subject_templates || {}) };
      if (editingTemplate && editingTemplate !== subject) {
        delete updated[editingTemplate];
      }
      updated[subject] = { message, delay_minutes: newTemplateDelay };
      updateSetting('followup_subject_templates', updated);
      setNewTemplateSubject('');
      setNewTemplateMessage('');
      setNewTemplateDelay(5);
      setEditingTemplate(null);
    }
  };

  const handleCancelEditTemplate = () => {
    setNewTemplateSubject('');
    setNewTemplateMessage('');
    setNewTemplateDelay(5);
    setEditingTemplate(null);
  };

  const needsTenant = user?.is_global_admin && !selectedTenantId;

  if (needsTenant) {
    return (
      <div className="sms-page">
        <EmptyState
          icon="SMS"
          title="Select a tenant to manage SMS settings"
          description="Please select a tenant from the dropdown above."
        />
      </div>
    );
  }

  if (loading) {
    return (
      <div className="sms-page">
        <LoadingState message="Loading SMS settings..." fullPage />
      </div>
    );
  }

  if (error && !error.includes('Not Found')) {
    if (error.includes('Tenant context')) {
      return (
        <div className="sms-page">
          <EmptyState
            icon="SMS"
            title="Select a tenant to manage SMS settings"
            description="Please select a tenant from the dropdown above."
          />
        </div>
      );
    }
    return (
      <div className="sms-page">
        <ErrorState message={error} onRetry={fetchSettings} />
      </div>
    );
  }

  return (
    <div className="sms-page">
      {/* Sticky Save Bar */}
      <div className={`sms-save-bar ${isDirty ? 'sms-save-bar--visible' : ''}`}>
        <div className="sms-save-bar__content">
          <span className="sms-save-bar__text">You have unsaved changes</span>
          <div className="sms-save-bar__actions">
            <button
              type="button"
              className="sms-btn sms-btn--ghost"
              onClick={handleCancel}
              disabled={saving}
            >
              Cancel
            </button>
            <button
              type="button"
              className="sms-btn sms-btn--primary"
              onClick={saveSettings}
              disabled={saving}
            >
              {saving ? 'Saving...' : 'Save Changes'}
            </button>
          </div>
        </div>
      </div>

      {/* Toast Notification */}
      {toast && (
        <div className={`sms-toast sms-toast--${toast.type}`}>
          {toast.type === 'success' ? '✓' : '!'} {toast.message}
        </div>
      )}

      {/* Header */}
      <header className="sms-header">
        <h1 className="sms-header__title">SMS Settings</h1>
        <p className="sms-header__subtitle">Control when we reply and what messages we send.</p>
      </header>

      <div className="sms-cards">
        {/* Card A: SMS Line */}
        <section className="sms-card">
          <div className="sms-card__header">
            <h2 className="sms-card__title">SMS Line</h2>
          </div>
          <div className="sms-card__body">
            <div className="sms-field">
              <label className="sms-field__label">Assigned Number</label>
              <div className="sms-field__value">
                {user?.is_global_admin ? (
                  /* Admin: Editable input */
                  <div className="sms-phone-edit">
                    <input
                      type="tel"
                      className="sms-input sms-input--phone"
                      value={phoneNumberDraft}
                      onChange={(e) => setPhoneNumberDraft(e.target.value)}
                      placeholder="+1 (555) 123-4567"
                    />
                    {phoneNumberDraft && (
                      <span className={`sms-status-badge ${phoneNumberDraft === (originalSettings?.phone_number || '') ? 'sms-status-badge--active' : 'sms-status-badge--modified'}`}>
                        {phoneNumberDraft === (originalSettings?.phone_number || '') ? 'Active' : 'Modified'}
                      </span>
                    )}
                    <p className="sms-field__hint">
                      E.164 format preferred (e.g., +15551234567). US numbers can use (555) 123-4567.
                    </p>
                  </div>
                ) : (
                  /* Non-admin: Read-only display */
                  settings.phone_number ? (
                    <div className="sms-phone-status">
                      <span className="sms-phone-number">{settings.phone_number}</span>
                      <span className="sms-status-badge sms-status-badge--active">Active</span>
                    </div>
                  ) : (
                    <div className="sms-phone-status">
                      <span className="sms-status-badge sms-status-badge--inactive">Not Assigned</span>
                      <span className="sms-field__hint">Contact support to assign a number.</span>
                    </div>
                  )
                )}
              </div>
            </div>

            <div className="sms-field sms-field--toggle">
              <label className="sms-toggle" htmlFor="sms-enabled">
                <input
                  id="sms-enabled"
                  type="checkbox"
                  checked={settings.is_enabled}
                  onChange={(e) => updateSetting('is_enabled', e.target.checked)}
                  disabled={user?.is_global_admin ? !phoneNumberDraft : !settings.phone_number}
                  className="sms-toggle__input"
                />
                <span className="sms-toggle__switch" />
                <span className="sms-toggle__label">SMS Enabled</span>
              </label>
              <p className="sms-field__description">
                {(user?.is_global_admin ? phoneNumberDraft : settings.phone_number)
                  ? 'When enabled, the system can send and receive SMS messages.'
                  : 'Assign a phone number to enable SMS messaging.'}
              </p>
            </div>
          </div>
        </section>

        {/* Card B: Lead Notifications */}
        <section className="sms-card">
          <div className="sms-card__header">
            <h2 className="sms-card__title">Lead Notifications</h2>
            <span className="sms-card__badge sms-card__badge--new">NEW</span>
          </div>
          <div className="sms-card__body">
            <p className="sms-card__description">
              Get notified via SMS when the AI detects a customer with high enrollment intent.
            </p>

            {/* Enable Toggle */}
            <div className="sms-field sms-field--toggle">
              <label className="sms-toggle" htmlFor="lead-notification-enabled">
                <input
                  id="lead-notification-enabled"
                  type="checkbox"
                  checked={settings.lead_notification_enabled}
                  onChange={(e) => updateSetting('lead_notification_enabled', e.target.checked)}
                  className="sms-toggle__input"
                />
                <span className="sms-toggle__switch" />
                <span className="sms-toggle__label">Enable Lead Notifications</span>
              </label>
              <p className="sms-field__description">
                Receive real-time SMS alerts when a potential customer shows strong interest in enrolling.
              </p>
            </div>

            {/* Notification Phone */}
            <div className="sms-field">
              <label className="sms-field__label">Notification Phone</label>
              <input
                type="tel"
                className="sms-input sms-input--phone"
                value={settings.lead_notification_phone || ''}
                onChange={(e) => updateSetting('lead_notification_phone', e.target.value)}
                placeholder="Use business phone"
                disabled={!settings.lead_notification_enabled}
              />
              <p className="sms-field__hint">
                Leave blank to receive alerts at your business profile phone number.
              </p>
            </div>

            {/* Channel Selection */}
            <div className="sms-field">
              <label className="sms-field__label">Monitor Channels</label>
              <div className="sms-chip-group">
                {['sms', 'chat', 'voice', 'email'].map((channel) => (
                  <button
                    key={channel}
                    type="button"
                    className={`sms-chip ${settings.lead_notification_channels.includes(channel) ? 'sms-chip--active' : ''}`}
                    onClick={() => {
                      const channels = settings.lead_notification_channels;
                      if (channels.includes(channel)) {
                        updateSetting('lead_notification_channels', channels.filter(c => c !== channel));
                      } else {
                        updateSetting('lead_notification_channels', [...channels, channel]);
                      }
                    }}
                    disabled={!settings.lead_notification_enabled}
                  >
                    {channel === 'sms' ? 'SMS' : channel.charAt(0).toUpperCase() + channel.slice(1)}
                  </button>
                ))}
              </div>
              <p className="sms-field__hint">
                Select which channels to monitor for high-intent leads.
              </p>
            </div>

            {/* Quiet Hours Toggle */}
            <div className="sms-field sms-field--toggle">
              <label className="sms-toggle" htmlFor="lead-notification-quiet-hours">
                <input
                  id="lead-notification-quiet-hours"
                  type="checkbox"
                  checked={settings.lead_notification_quiet_hours_enabled}
                  onChange={(e) => updateSetting('lead_notification_quiet_hours_enabled', e.target.checked)}
                  disabled={!settings.lead_notification_enabled}
                  className="sms-toggle__input"
                />
                <span className="sms-toggle__switch" />
                <span className="sms-toggle__label">Respect Quiet Hours</span>
              </label>
              <p className="sms-field__description">
                No notifications between 9 PM and 8 AM in your timezone.
              </p>
            </div>
          </div>
        </section>

        {/* Card C: SMS Follow-up for Email Leads */}
        <section className="sms-card">
          <div className="sms-card__header">
            <h2 className="sms-card__title">SMS Follow-up for Email Leads</h2>
          </div>
          <div className="sms-card__body">
            <p className="sms-card__description">
              Automatically send an SMS follow-up when a lead is captured from an email.
            </p>

            {/* Enable Toggle */}
            <div className="sms-field sms-field--toggle">
              <label className="sms-toggle" htmlFor="followup-enabled">
                <input
                  id="followup-enabled"
                  type="checkbox"
                  checked={settings.followup_enabled}
                  onChange={(e) => updateSetting('followup_enabled', e.target.checked)}
                  className="sms-toggle__input"
                />
                <span className="sms-toggle__switch" />
                <span className="sms-toggle__label">SMS follow-up enabled</span>
              </label>
              <p className="sms-field__description">
                When enabled, leads captured from email get a text: the Auto-Reply Template whose phrase matches the email subject; otherwise the default message below; otherwise an AI-written message.
              </p>
            </div>

            {settings.followup_enabled && (
              <>
                {/* Auto-Reply Templates */}
                <div className="sms-field">
                  <label className="sms-field__label">Auto-Reply Templates</label>
                  <p className="sms-field__hint" style={{ marginBottom: '0.75rem' }}>
                    Set up automatic SMS replies for emails. Each template triggers when an email subject starts with the phrase you specify (Re:/Fwd: prefixes are ignored).
                  </p>

                  {(!settings.followup_subject_templates || Object.keys(settings.followup_subject_templates).length === 0) ? (
                    <div className="sms-template-empty">
                      No templates yet. Add one below to start sending automatic SMS replies.
                    </div>
                  ) : (
                    <div className="sms-template-list">
                      {Object.entries(settings.followup_subject_templates).map(([subject, templateData]) => (
                        <div key={subject} className="sms-template-item">
                          <div className="sms-template-header">
                            <span className="sms-template-subject">Emails starting with "{subject}"</span>
                            <span className="sms-template-delay">Sends after {getTemplateDelay(templateData)} min</span>
                            <div className="sms-template-actions">
                              <button
                                type="button"
                                className="sms-template-edit"
                                onClick={() => handleEditTemplate(subject)}
                              >
                                Edit
                              </button>
                              <button
                                type="button"
                                className="sms-template-remove"
                                onClick={() => handleRemoveTemplate(subject)}
                              >
                                ×
                              </button>
                            </div>
                          </div>
                          <div className="sms-template-message">{getTemplateMessage(templateData)}</div>
                        </div>
                      ))}
                    </div>
                  )}

                  <div className="sms-template-form">
                    <h4 className="sms-template-form__title">{editingTemplate ? 'Edit Template' : 'Add New Template'}</h4>
                    <div className="sms-field">
                      <label className="sms-field__label" htmlFor="template-subject">Match emails starting with</label>
                      <input
                        ref={templateSubjectInputRef}
                        id="template-subject"
                        type="text"
                        className="sms-input"
                        value={newTemplateSubject}
                        onChange={(e) => setNewTemplateSubject(e.target.value)}
                        placeholder="e.g., Get In Touch"
                      />
                    </div>
                    <div className="sms-template-form__row">
                      <div className="sms-field sms-template-form__message">
                        <label className="sms-field__label" htmlFor="template-message">SMS Message</label>
                        <textarea
                          id="template-message"
                          className="sms-textarea"
                          value={newTemplateMessage}
                          onChange={(e) => setNewTemplateMessage(e.target.value)}
                          placeholder="Hi, {first_name}. Thank you for reaching out..."
                          rows={3}
                        />
                        <p className="sms-field__hint">
                          Use {'{first_name}'} or {'{name}'} as placeholders for the lead's name.
                        </p>
                      </div>
                      <div className="sms-field sms-template-form__delay">
                        <label className="sms-field__label" htmlFor="template-delay">Send after</label>
                        <div className="sms-input-group">
                          <input
                            id="template-delay"
                            type="number"
                            className="sms-input sms-input--number"
                            min="0"
                            max="60"
                            value={newTemplateDelay}
                            onChange={(e) => setNewTemplateDelay(parseInt(e.target.value, 10) || 0)}
                          />
                          <span className="sms-input-group__suffix">min</span>
                        </div>
                      </div>
                    </div>
                    <div className="sms-template-form__actions">
                      {editingTemplate ? (
                        <>
                          <button
                            type="button"
                            className="sms-btn sms-btn--secondary"
                            onClick={handleCancelEditTemplate}
                          >
                            Cancel
                          </button>
                          <button
                            type="button"
                            className="sms-btn sms-btn--primary"
                            onClick={handleSaveEditTemplate}
                            disabled={!newTemplateSubject.trim() || !newTemplateMessage.trim()}
                          >
                            Save Changes
                          </button>
                        </>
                      ) : (
                        <button
                          type="button"
                          className="sms-btn sms-btn--secondary"
                          onClick={handleAddTemplate}
                          disabled={!newTemplateSubject.trim() || !newTemplateMessage.trim()}
                        >
                          Add Template
                        </button>
                      )}
                    </div>
                  </div>
                </div>

                {/* Default message when no template matches */}
                <div className="sms-field">
                  <label className="sms-field__label" htmlFor="followup-default-message">Default message (no template matched)</label>
                  <textarea
                    id="followup-default-message"
                    className="sms-textarea"
                    value={settings.followup_initial_message || ''}
                    onChange={(e) => updateSetting('followup_initial_message', e.target.value)}
                    placeholder="Leave blank to let the AI write the first message"
                    rows={3}
                  />
                  <p className="sms-field__hint">
                    Sent when no Auto-Reply Template matches the lead. Use {'{first_name}'} or {'{name}'} as placeholders. Leave blank to let the AI write it.
                  </p>
                </div>
              </>
            )}
          </div>
        </section>

      </div>

      {/* Bottom Save Button (always visible) */}
      <div className="sms-actions">
        <button
          type="button"
          className="sms-btn sms-btn--primary sms-btn--lg"
          onClick={saveSettings}
          disabled={saving || !isDirty}
        >
          {saving ? 'Saving...' : 'Save Settings'}
        </button>
      </div>

      <style>{`
        .sms-page {
          max-width: 720px;
          margin: 0 auto;
          padding: 1rem 1.5rem 3rem;
        }

        /* Sticky Save Bar */
        .sms-save-bar {
          position: fixed;
          top: 0;
          left: 0;
          right: 0;
          z-index: 100;
          background: #1a1a1a;
          transform: translateY(-100%);
          transition: transform 0.2s ease;
        }
        .sms-save-bar--visible {
          transform: translateY(0);
        }
        .sms-save-bar__content {
          max-width: 720px;
          margin: 0 auto;
          padding: 0.75rem 1.5rem;
          display: flex;
          align-items: center;
          justify-content: space-between;
          gap: 1rem;
        }
        .sms-save-bar__text {
          color: #fff;
          font-size: 0.875rem;
          font-weight: 500;
        }
        .sms-save-bar__actions {
          display: flex;
          gap: 0.5rem;
        }

        /* Toast */
        .sms-toast {
          position: fixed;
          bottom: 1.5rem;
          left: 50%;
          transform: translateX(-50%);
          padding: 0.75rem 1.25rem;
          border-radius: 8px;
          font-size: 0.875rem;
          font-weight: 500;
          z-index: 200;
          animation: slideUp 0.3s ease;
        }
        .sms-toast--success {
          background: #065f46;
          color: #fff;
        }
        .sms-toast--error {
          background: #991b1b;
          color: #fff;
        }
        @keyframes slideUp {
          from { opacity: 0; transform: translate(-50%, 10px); }
          to { opacity: 1; transform: translate(-50%, 0); }
        }

        /* Header */
        .sms-header {
          margin-bottom: 1.5rem;
        }
        .sms-header__title {
          font-size: 1.5rem;
          font-weight: 600;
          color: #111;
          margin: 0 0 0.25rem;
        }
        .sms-header__subtitle {
          font-size: 0.9375rem;
          color: #666;
          margin: 0;
        }

        /* Cards */
        .sms-cards {
          display: flex;
          flex-direction: column;
          gap: 1rem;
        }
        .sms-card {
          background: #fff;
          border: 1px solid #e5e5e5;
          border-radius: 12px;
          overflow: hidden;
        }
        .sms-card--disabled {
          opacity: 0.6;
          pointer-events: none;
        }
        .sms-card__header {
          display: flex;
          align-items: center;
          justify-content: space-between;
          padding: 1rem 1.25rem;
          border-bottom: 1px solid #f0f0f0;
          background: #fafafa;
        }
        .sms-card__title {
          font-size: 1rem;
          font-weight: 600;
          color: #111;
          margin: 0;
        }
        .sms-card__badge {
          font-size: 0.6875rem;
          font-weight: 600;
          text-transform: uppercase;
          letter-spacing: 0.03em;
          padding: 0.25rem 0.5rem;
          border-radius: 4px;
          background: #f3f4f6;
          color: #6b7280;
        }
        .sms-card__badge--new {
          background: #dbeafe;
          color: #1e40af;
        }
        .sms-card__body {
          padding: 1.25rem;
          display: flex;
          flex-direction: column;
          gap: 1rem;
        }
        .sms-card__description {
          font-size: 0.875rem;
          color: #666;
          margin: 0;
          line-height: 1.5;
        }

        /* Fields */
        .sms-field {
          display: flex;
          flex-direction: column;
          gap: 0.375rem;
        }
        .sms-field--row {
          flex-direction: row;
          align-items: center;
          gap: 0.75rem;
        }
        .sms-field--toggle {
          gap: 0.25rem;
        }
        .sms-field__label {
          font-size: 0.875rem;
          font-weight: 500;
          color: #333;
        }
        .sms-field__value {
          display: flex;
          flex-direction: column;
          gap: 0.25rem;
        }
        .sms-field__description {
          font-size: 0.8125rem;
          color: #666;
          margin: 0;
          line-height: 1.4;
        }
        .sms-field__hint {
          font-size: 0.75rem;
          color: #888;
          margin-top: 0.25rem;
        }

        /* Phone Status */
        .sms-phone-status {
          display: flex;
          align-items: center;
          gap: 0.75rem;
          flex-wrap: wrap;
        }
        .sms-phone-number {
          font-size: 1.125rem;
          font-weight: 600;
          font-family: ui-monospace, monospace;
          color: #111;
        }
        .sms-status-badge {
          font-size: 0.6875rem;
          font-weight: 600;
          text-transform: uppercase;
          letter-spacing: 0.03em;
          padding: 0.25rem 0.5rem;
          border-radius: 4px;
        }
        .sms-status-badge--active {
          background: #dcfce7;
          color: #166534;
        }
        .sms-status-badge--inactive {
          background: #fef3c7;
          color: #92400e;
        }
        .sms-status-badge--modified {
          background: #dbeafe;
          color: #1e40af;
        }

        /* Admin Phone Edit */
        .sms-phone-edit {
          display: flex;
          flex-direction: column;
          gap: 0.5rem;
        }
        .sms-input {
          padding: 0.5rem 0.75rem;
          font-size: 0.875rem;
          border: 1px solid #d1d5db;
          border-radius: 6px;
          background: #fff;
          color: #111;
          transition: border-color 0.2s, box-shadow 0.2s;
        }
        .sms-input:focus {
          outline: none;
          border-color: #4f46e5;
          box-shadow: 0 0 0 3px rgba(79, 70, 229, 0.15);
        }
        .sms-input--phone {
          font-size: 1rem;
          font-family: ui-monospace, monospace;
          max-width: 280px;
        }

        /* Toggle Switch */
        .sms-toggle {
          display: flex;
          align-items: center;
          gap: 0.75rem;
          cursor: pointer;
        }
        .sms-toggle__input {
          position: absolute;
          opacity: 0;
          width: 0;
          height: 0;
        }
        .sms-toggle__switch {
          position: relative;
          width: 44px;
          height: 24px;
          background: #d1d5db;
          border-radius: 12px;
          transition: background 0.2s;
          flex-shrink: 0;
        }
        .sms-toggle__switch::after {
          content: '';
          position: absolute;
          top: 2px;
          left: 2px;
          width: 20px;
          height: 20px;
          background: #fff;
          border-radius: 50%;
          transition: transform 0.2s;
          box-shadow: 0 1px 3px rgba(0,0,0,0.15);
        }
        .sms-toggle__input:checked + .sms-toggle__switch {
          background: #4f46e5;
        }
        .sms-toggle__input:checked + .sms-toggle__switch::after {
          transform: translateX(20px);
        }
        .sms-toggle__input:focus-visible + .sms-toggle__switch {
          box-shadow: 0 0 0 3px rgba(79, 70, 229, 0.3);
        }
        .sms-toggle__input:disabled + .sms-toggle__switch {
          opacity: 0.5;
          cursor: not-allowed;
        }
        .sms-toggle__label {
          font-size: 0.9375rem;
          font-weight: 500;
          color: #111;
        }

        /* Select */
        .sms-select {
          padding: 0.5rem 0.75rem;
          font-size: 0.875rem;
          border: 1px solid #d1d5db;
          border-radius: 6px;
          background: #fff;
          color: #111;
          min-width: 180px;
        }
        .sms-select:focus {
          outline: none;
          border-color: #4f46e5;
          box-shadow: 0 0 0 3px rgba(79, 70, 229, 0.15);
        }

        /* Summary */
        .sms-summary {
          display: flex;
          align-items: center;
          gap: 0.5rem;
          padding: 0.625rem 0.875rem;
          background: #f0f9ff;
          border-radius: 8px;
          border: 1px solid #bae6fd;
        }
        .sms-summary__icon {
          font-size: 1rem;
        }
        .sms-summary__text {
          font-size: 0.8125rem;
          color: #0369a1;
          font-weight: 500;
        }

        /* Schedule Grid */
        .sms-schedule {
          border: 1px solid #e5e5e5;
          border-radius: 8px;
          overflow: hidden;
        }
        .sms-schedule__header {
          display: grid;
          grid-template-columns: 100px 1fr 80px;
          gap: 0.5rem;
          padding: 0.625rem 0.875rem;
          background: #f9fafb;
          border-bottom: 1px solid #e5e5e5;
          font-size: 0.6875rem;
          font-weight: 600;
          text-transform: uppercase;
          letter-spacing: 0.05em;
          color: #6b7280;
        }
        .sms-schedule__col--status {
          text-align: center;
        }
        .sms-schedule__row {
          display: grid;
          grid-template-columns: 100px 1fr 80px;
          gap: 0.5rem;
          padding: 0.625rem 0.875rem;
          align-items: center;
          border-bottom: 1px solid #f0f0f0;
        }
        .sms-schedule__row:last-child {
          border-bottom: none;
        }
        .sms-schedule__row--closed {
          background: #fafafa;
        }
        .sms-schedule__day {
          font-size: 0.875rem;
          font-weight: 500;
          color: #333;
        }
        .sms-schedule__times {
          display: flex;
          align-items: center;
          gap: 0.5rem;
        }
        .sms-schedule__sep {
          font-size: 0.75rem;
          color: #888;
        }
        .sms-schedule__closed-label {
          font-size: 0.8125rem;
          color: #888;
          font-style: italic;
        }
        .sms-time-input {
          padding: 0.375rem 0.5rem;
          font-size: 0.8125rem;
          border: 1px solid #d1d5db;
          border-radius: 6px;
          width: 100px;
        }
        .sms-time-input:focus {
          outline: none;
          border-color: #4f46e5;
        }
        .sms-closed-toggle {
          padding: 0.375rem 0.625rem;
          font-size: 0.75rem;
          font-weight: 500;
          border: 1px solid #d1d5db;
          border-radius: 6px;
          background: #fff;
          color: #4b5563;
          cursor: pointer;
          transition: all 0.15s;
        }
        .sms-closed-toggle:hover {
          border-color: #9ca3af;
        }
        .sms-closed-toggle--active {
          background: #fee2e2;
          border-color: #fca5a5;
          color: #991b1b;
        }

        /* Radio Group */
        .sms-radio-group {
          display: flex;
          flex-direction: column;
          gap: 0.75rem;
        }
        .sms-radio {
          display: flex;
          align-items: flex-start;
          gap: 0.75rem;
          cursor: pointer;
          padding: 0.75rem;
          border: 1px solid #e5e5e5;
          border-radius: 8px;
          transition: all 0.15s;
        }
        .sms-radio:hover {
          border-color: #c7d2fe;
          background: #f5f5ff;
        }
        .sms-radio:has(.sms-radio__input:checked) {
          border-color: #4f46e5;
          background: #eef2ff;
        }
        .sms-radio__input {
          position: absolute;
          opacity: 0;
        }
        .sms-radio__mark {
          width: 20px;
          height: 20px;
          border: 2px solid #d1d5db;
          border-radius: 50%;
          flex-shrink: 0;
          position: relative;
          margin-top: 2px;
        }
        .sms-radio__input:checked + .sms-radio__mark {
          border-color: #4f46e5;
        }
        .sms-radio__input:checked + .sms-radio__mark::after {
          content: '';
          position: absolute;
          top: 4px;
          left: 4px;
          width: 8px;
          height: 8px;
          background: #4f46e5;
          border-radius: 50%;
        }
        .sms-radio__content {
          display: flex;
          flex-direction: column;
          gap: 0.125rem;
        }
        .sms-radio__label {
          font-size: 0.9375rem;
          font-weight: 500;
          color: #111;
        }
        .sms-radio__description {
          font-size: 0.8125rem;
          color: #666;
        }

        /* Textarea */
        .sms-field--textarea {
          gap: 0.5rem;
        }
        .sms-textarea-wrapper {
          position: relative;
        }
        .sms-textarea {
          width: 100%;
          padding: 0.75rem;
          font-size: 0.875rem;
          font-family: inherit;
          border: 1px solid #d1d5db;
          border-radius: 8px;
          resize: none;
          line-height: 1.5;
        }
        .sms-textarea:focus {
          outline: none;
          border-color: #4f46e5;
          box-shadow: 0 0 0 3px rgba(79, 70, 229, 0.15);
        }
        .sms-textarea__count {
          position: absolute;
          bottom: 0.5rem;
          right: 0.75rem;
          font-size: 0.6875rem;
          color: #9ca3af;
        }

        /* Input */
        .sms-input-group {
          display: flex;
          align-items: center;
          gap: 0.5rem;
        }
        .sms-input {
          padding: 0.5rem 0.75rem;
          font-size: 0.875rem;
          border: 1px solid #d1d5db;
          border-radius: 6px;
        }
        .sms-input--number {
          width: 80px;
          text-align: center;
        }
        .sms-input:focus {
          outline: none;
          border-color: #4f46e5;
          box-shadow: 0 0 0 3px rgba(79, 70, 229, 0.15);
        }
        .sms-input-group__suffix {
          font-size: 0.875rem;
          color: #666;
        }

        /* Chip Group */
        .sms-chip-group {
          display: flex;
          gap: 0.5rem;
          flex-wrap: wrap;
        }
        .sms-chip {
          padding: 0.5rem 1rem;
          font-size: 0.8125rem;
          font-weight: 500;
          border: 1px solid #d1d5db;
          border-radius: 20px;
          background: #fff;
          color: #4b5563;
          cursor: pointer;
          transition: all 0.15s;
        }
        .sms-chip:hover {
          border-color: #a5b4fc;
          background: #f5f5ff;
        }
        .sms-chip--active {
          background: #4f46e5;
          border-color: #4f46e5;
          color: #fff;
        }
        .sms-chip--active:hover {
          background: #4338ca;
          border-color: #4338ca;
        }

        /* Buttons */
        .sms-btn {
          padding: 0.5rem 1rem;
          font-size: 0.875rem;
          font-weight: 500;
          border-radius: 6px;
          cursor: pointer;
          transition: all 0.15s;
          border: none;
        }
        .sms-btn:disabled {
          opacity: 0.5;
          cursor: not-allowed;
        }
        .sms-btn--primary {
          background: #4f46e5;
          color: #fff;
        }
        .sms-btn--primary:hover:not(:disabled) {
          background: #4338ca;
        }
        .sms-btn--ghost {
          background: transparent;
          color: #fff;
          border: 1px solid rgba(255,255,255,0.3);
        }
        .sms-btn--ghost:hover:not(:disabled) {
          background: rgba(255,255,255,0.1);
        }
        .sms-btn--lg {
          padding: 0.75rem 2rem;
          font-size: 1rem;
        }
        .sms-btn--secondary {
          background: #fff;
          color: #4b5563;
          border: 1px solid #d1d5db;
        }
        .sms-btn--secondary:hover:not(:disabled) {
          background: #f9fafb;
          border-color: #9ca3af;
        }

        /* Template Styles */
        .sms-template-empty {
          padding: 1rem;
          background: #f9fafb;
          border: 1px dashed #d1d5db;
          border-radius: 8px;
          color: #6b7280;
          font-size: 0.875rem;
          text-align: center;
        }
        .sms-template-list {
          display: flex;
          flex-direction: column;
          gap: 0.75rem;
          margin-bottom: 1rem;
        }
        .sms-template-item {
          padding: 0.875rem;
          background: #fff;
          border: 1px solid #e5e5e5;
          border-radius: 8px;
        }
        .sms-template-header {
          display: flex;
          align-items: center;
          gap: 0.75rem;
          margin-bottom: 0.5rem;
          flex-wrap: wrap;
        }
        .sms-template-subject {
          font-size: 0.875rem;
          font-weight: 600;
          color: #111;
        }
        .sms-template-delay {
          font-size: 0.75rem;
          padding: 0.25rem 0.5rem;
          background: #dcfce7;
          color: #166534;
          border-radius: 4px;
          font-weight: 500;
        }
        .sms-template-actions {
          margin-left: auto;
          display: flex;
          gap: 0.5rem;
        }
        .sms-template-edit {
          padding: 0.25rem 0.5rem;
          font-size: 0.75rem;
          background: #fff;
          border: 1px solid #d1d5db;
          border-radius: 4px;
          cursor: pointer;
        }
        .sms-template-edit:hover {
          background: #f9fafb;
        }
        .sms-template-remove {
          padding: 0.25rem 0.5rem;
          font-size: 0.875rem;
          font-weight: 600;
          background: #fff;
          border: 1px solid #fca5a5;
          border-radius: 4px;
          color: #dc2626;
          cursor: pointer;
        }
        .sms-template-remove:hover {
          background: #fef2f2;
        }
        .sms-template-message {
          font-size: 0.8125rem;
          color: #4b5563;
          line-height: 1.5;
        }
        .sms-template-form {
          padding: 1rem;
          background: #f9fafb;
          border-radius: 8px;
          margin-top: 1rem;
        }
        .sms-template-form__title {
          font-size: 0.9375rem;
          font-weight: 600;
          margin: 0 0 1rem;
          color: #111;
        }
        .sms-template-form__row {
          display: grid;
          grid-template-columns: 1fr auto;
          gap: 1rem;
          margin-top: 1rem;
        }
        .sms-template-form__message {
          flex: 1;
        }
        .sms-template-form__delay {
          width: 120px;
        }
        .sms-template-form__actions {
          display: flex;
          justify-content: flex-end;
          gap: 0.5rem;
          margin-top: 1rem;
        }

        /* Actions */
        .sms-actions {
          margin-top: 1.5rem;
          display: flex;
          justify-content: flex-start;
        }

        /* Responsive */
        @media (max-width: 640px) {
          .sms-page {
            padding: 1rem;
          }
          .sms-field--row {
            flex-direction: column;
            align-items: flex-start;
          }
          .sms-schedule__header,
          .sms-schedule__row {
            grid-template-columns: 1fr;
            gap: 0.375rem;
          }
          .sms-schedule__col--status {
            text-align: left;
          }
          .sms-schedule__times {
            flex-wrap: wrap;
          }
          .sms-save-bar__content {
            padding: 0.75rem 1rem;
            flex-direction: column;
            gap: 0.75rem;
          }
        }
      `}</style>
    </div>
  );
}
