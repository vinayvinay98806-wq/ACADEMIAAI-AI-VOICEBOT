import { useVoiceCopilot } from './hooks/useVoiceCopilot';
import { Header } from './components/layout/Header';
import { MockModeBanner } from './components/layout/MockModeBanner';
import { AlertBanner } from './components/layout/AlertBanner';
import { VoiceControlPanel } from './components/voice/VoiceControlPanel';
import { ContextSourcePanel } from './components/context/ContextSourcePanel';
import { TranscriptPanel } from './components/transcript/TranscriptPanel';
import { AIResponsePanel } from './components/transcript/AIResponsePanel';
import { WorkflowTracker } from './components/workflow/WorkflowTracker';
import { PendingActionsList } from './components/approval/PendingActionsList';
import { ActionApprovalModal } from './components/approval/ActionApprovalModal';
import './styles/dashboard.css';

export function App() {
  const {
    apiConfig,
    voiceState,
    audioLevel,
    startListening,
    pauseListening,
    resumeListening,
    stopListening,
    simulateVoicePrompt,
    connectionStatus,
    toggleConnection,
    reconnect,
    simulateBackendTimeout,
    isLoading,
    microphoneStatus,
    requestMicrophonePermission,
    retryMicrophonePermission,
    screenContext,
    toggleScreenContext,
    academicSources,
    privacyShieldActive,
    togglePrivacyShield,
    transcripts,
    clearTranscripts,
    workflows,
    retryWorkflowStep,
    sensitiveActions,
    selectedAction,
    setSelectedAction,
    approveAction,
    rejectAction,
    notifications,
    dismissNotification,
    addNotification,
    sessionDuration,
  } = useVoiceCopilot();

  // Find latest AI response for the active synthesis panel
  const latestAiResponse = [...transcripts].reverse().find((t) => t.speaker === 'ai');

  const handleTriggerTestAlert = () => {
    addNotification(
      'error',
      'Microphone Buffer Warning',
      'Audio packet latency exceeded 250ms threshold. Adaptive jitter buffer active.',
      () => {
        addNotification('success', 'Jitter Resolved', 'Audio buffer latency normalized to 20ms.');
      },
      'Reset Buffer'
    );
  };

  return (
    <div className="dashboard-root">
      {/* Keyboard Skip Link */}
      <a href="#main-content" className="skip-to-content">
        Skip to main content
      </a>

      {/* Visible Backend Mode Indicator Banner (driven by actual config state) */}
      <MockModeBanner mockMode={apiConfig.mockMode} baseUrl={apiConfig.baseUrl} />

      {/* Header bar */}
      <Header
        sessionDuration={sessionDuration}
        connectionStatus={connectionStatus}
        voiceState={voiceState}
        screenContextEnabled={screenContext.captureEnabled}
        toggleConnection={toggleConnection}
        onTriggerTestAlert={handleTriggerTestAlert}
        onSimulateTimeout={simulateBackendTimeout}
      />

      {/* Semantic Navigation Landmark for Keyboard Section Jumping */}
      <nav className="dashboard-nav" aria-label="Dashboard sections">
        <a href="#voice-control-section" className="nav-jump-link">Voice Controls</a>
        <a href="#context-source-section" className="nav-jump-link">Context &amp; Sources</a>
        <a href="#transcript-section" className="nav-jump-link">Transcript</a>
        <a href="#ai-response-section" className="nav-jump-link">AI Response</a>
        <a href="#workflow-section" className="nav-jump-link">Workflow</a>
        <a href="#approvals-section" className="nav-jump-link">Approvals</a>
      </nav>

      {/* Global Toast / Alert Banner Stack */}
      <AlertBanner notifications={notifications} onDismiss={dismissNotification} />

      {/* Exactly one primary Main Landmark */}
      <main id="main-content" className="dashboard-grid" tabIndex={-1}>
        {/* Left Column: Voice Interaction & Context Grounding */}
        <div className="column-left">
          <div id="voice-control-section">
            <VoiceControlPanel
              voiceState={voiceState}
              audioLevel={audioLevel}
              connectionStatus={connectionStatus}
              isLoading={isLoading}
              microphoneStatus={microphoneStatus}
              screenContextEnabled={screenContext.captureEnabled}
              onStartListening={startListening}
              onPauseListening={pauseListening}
              onResumeListening={resumeListening}
              onStopListening={stopListening}
              onSimulatePrompt={simulateVoicePrompt}
              onToggleScreenContext={toggleScreenContext}
              onReconnect={reconnect}
              onRequestMicPermission={() => {
                void requestMicrophonePermission();
              }}
              onRetryMicPermission={() => {
                void retryMicrophonePermission();
              }}
            />
          </div>

          <div id="context-source-section">
            <ContextSourcePanel
              screenContext={screenContext}
              academicSources={academicSources}
              privacyShieldActive={privacyShieldActive}
              onToggleScreenContext={toggleScreenContext}
              onTogglePrivacyShield={togglePrivacyShield}
              isLoading={isLoading}
            />
          </div>
        </div>

        {/* Center Column: Live Speech Transcript & AI Synthesis Output */}
        <div className="column-center">
          <div id="transcript-section">
            <TranscriptPanel
              transcripts={transcripts}
              onClear={clearTranscripts}
              isLoading={isLoading}
            />
          </div>

          <div id="ai-response-section">
            <AIResponsePanel
              latestAiResponse={latestAiResponse}
              voiceState={voiceState}
              isLoading={isLoading}
            />
          </div>
        </div>

        {/* Right Column: Workflow Tracker & Sensitive Action Approvals */}
        <div className="column-right">
          <div id="workflow-section">
            <WorkflowTracker
              workflows={workflows}
              onRetryStep={retryWorkflowStep}
            />
          </div>

          <div id="approvals-section">
            <PendingActionsList
              actions={sensitiveActions}
              onReviewAction={(action) => setSelectedAction(action)}
            />
          </div>
        </div>
      </main>

      {/* Sensitive Action Approval Dialog (HITL Safeguard) */}
      {selectedAction && (
        <ActionApprovalModal
          key={selectedAction.id}
          action={selectedAction}
          onClose={() => setSelectedAction(null)}
          onApprove={approveAction}
          onReject={rejectAction}
        />
      )}
    </div>
  );
}

export default App;
