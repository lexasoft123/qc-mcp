// Loaded only by the isolated Electron test processes, before the first window.
const { app } = require('electron')
if (process.platform === 'darwin') app.setActivationPolicy('prohibited')
app.on('browser-window-created', (_event, win) => {
  // The production ready-to-show listener normally brings Patchbay forward.
  win.show = () => {}
  win.webContents.setBackgroundThrottling(false)
  win.on('show', () => { throw Error('A test window became visible') })
  win.on('focus', () => { throw Error('A test window took native focus') })
})
