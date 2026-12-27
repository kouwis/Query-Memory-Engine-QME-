// Says "now" every second. See app.js
onmessage = () => {
  postMessage("now");
  setInterval(() => postMessage("now"), 1000);
};
