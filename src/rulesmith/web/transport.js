// The one place the UI talks to the server. The live demo swaps this file for site/transport.js, which has none.
export const request = (path, options) => fetch(path, options);
export const link = (path) => path;
