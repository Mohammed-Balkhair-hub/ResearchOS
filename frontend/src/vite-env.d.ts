/// <reference types="vite/client" />
/// <reference types="vite-plugin-pwa/client" />

declare module 'cytoscape-fcose' {
  import type { Ext } from 'cytoscape';
  const fcose: Ext;
  export default fcose;
}
