import React from 'react';

export interface MockModeBannerProps {
  mockMode: boolean;
  baseUrl: string;
}

export const MockModeBanner: React.FC<MockModeBannerProps> = ({ mockMode, baseUrl }) => {
  return (
    <div
      className={`mode-banner ${mockMode ? 'mode-banner-mock' : 'mode-banner-live'}`}
      role="status"
      aria-live="polite"
      aria-label={`Backend mode: ${mockMode ? 'Mock Mode' : 'Live Backend Mode'}`}
    >
      <div className="mode-banner-content">
        <span className={`mode-pill ${mockMode ? 'pill-mock' : 'pill-live'}`}>
          <span className="mode-dot" aria-hidden="true" />
          {mockMode ? 'MOCK MODE' : 'LIVE BACKEND'}
        </span>
        <p className="mode-banner-text">
          {mockMode
            ? 'Demo Mode Active: Deterministic mock backend responses — no API keys or external services required.'
            : `Connected to live backend configuration at ${baseUrl}.`}
        </p>
      </div>
      <span className="mode-banner-endpoint" title="Configured API endpoint">
        <code>{mockMode ? 'adapter:mock' : baseUrl}</code>
      </span>
    </div>
  );
};
