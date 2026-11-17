document.addEventListener("DOMContentLoaded", () => {
  const picker = document.querySelector("[data-file-picker]");
  const file = document.querySelector("#file");
  if (picker && file) {
    picker.addEventListener("click", () => file.click());
    file.addEventListener("change", () => {
      document.querySelector("[data-file-name]").textContent =
        file.files[0]?.name || "尚未选择文件";
    });
  }
  const confirmationForm = document.querySelector("[data-confirm-form]");
  if (!confirmationForm) {
    return;
  }
  confirmationForm.addEventListener("submit", (event) => {
    if (!window.confirm("请确认票据信息已经核对无误。")) {
      event.preventDefault();
    }
  });
});
