// DOMINGRIX AI — upload transport for "New analysis".
// The only write request the frontend makes: POST /api/analyses (multipart), which the
// server stores in an isolated workspace and processes with the existing pipeline.
export function uploadAnalysis(apiBase, formData, onProgress) {
  return new Promise((resolve, reject) => {
    const xhr = new XMLHttpRequest();
    xhr.open("POST", `${apiBase}/analyses`);
    xhr.setRequestHeader("X-Domingrix-Upload", "1");
    xhr.setRequestHeader("Accept", "application/json");
    xhr.upload.addEventListener("progress", (e) => {
      if (e.lengthComputable && onProgress) onProgress(Math.round((100 * e.loaded) / e.total));
    });
    xhr.addEventListener("load", () => {
      let body = null;
      try { body = JSON.parse(xhr.responseText); } catch { /* non-JSON */ }
      if (xhr.status >= 200 && xhr.status < 300) resolve(body);
      else reject({ status: xhr.status, message: body?.error?.message || `HTTP ${xhr.status}`, code: body?.error?.code });
    });
    xhr.addEventListener("error", () => reject({ status: 0, network: true }));
    xhr.send(formData);
  });
}
