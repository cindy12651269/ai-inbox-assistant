// The only thing this does: a click on the toolbar button opens the side panel.
chrome.sidePanel.setPanelBehavior({ openPanelOnActionClick: true }).catch(() => {
  console.error("The side panel could not be tied to the button.");
});
