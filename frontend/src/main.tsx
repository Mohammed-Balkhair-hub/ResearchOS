import React from 'react';
import ReactDOM from 'react-dom/client';
import { registerSW } from 'virtual:pwa-register';
import App from './App';
import { AppProvider } from './lib/store';
import './index.css';

// The service worker only makes sense when the page is served over http(s) by the backend
// (installable PWA). Inside the Capacitor wrapper the app shell is already on the device.
if (window.location.protocol.startsWith('http')) {
  registerSW({ immediate: true });
}

ReactDOM.createRoot(document.getElementById('root') as HTMLElement).render(
  <React.StrictMode>
    <AppProvider>
      <App />
    </AppProvider>
  </React.StrictMode>,
);
