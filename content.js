let popup = document.getElementById("ai-vocab-popup");
if (!popup) {
  popup = document.createElement("div");
  popup.id = "ai-vocab-popup";
  document.body.appendChild(popup);
}

let lastSelectionRect = null;

// ۱. تشخیص انتخاب متن (بدون محدودیت طول سخت‌گیرانه)
document.addEventListener('mouseup', (event) => {
  if (popup.contains(event.target)) return;

  const selection = window.getSelection();
  const selectedText = selection.toString().trim();

  // اجازه می‌دهیم کلمات یا جملات منطقی انتخاب شوند
  if (selectedText.length > 0) {
    const range = selection.getRangeAt(0);
    lastSelectionRect = range.getBoundingClientRect();

    // نمایش وضعیت در حال بررسی و تنظیم موقعیت اولیه
    showLoadingContent();
    positionPopup();

    // ارسال به بک‌گراند
    chrome.runtime.sendMessage({
      action: "FETCH_MEANING",
      word: selectedText
    });
  }
});

// ۲. بستن پاپ‌آپ با کلیک بیرون
document.addEventListener('click', (event) => {
  if (popup && !popup.contains(event.target) && window.getSelection().toString().trim() === "") {
    hidePopup();
  }
});

// ۳. دریافت پاسخ نهایی و به‌روزرسانی محتوا + اصلاح مجدد موقعیت (جلوگیری از پرش)
chrome.runtime.onMessage.addListener((request, sender, sendResponse) => {
  if (request.action === "SHOW_RESULT") {
    showPopupContent(request.data.meaning, request.data.example);
    // چون اندازه متن عوض شده، دوباره موقعیت را بر اساس ارتفاع جدید تنظیم می‌کنیم
    positionPopup();
  }
});

function showPopupContent(meaning, example) {
  popup.innerHTML = `
    <div class="ai-vocab-body">
      <span>${meaning}</span>
      ${example ? `<br><small style="margin-top: 4px; display: block;">${example}</small>` : ''}
    </div>
  `;
}

function showLoadingContent() {
  popup.innerHTML = `
    <div class="ai-vocab-loading">
      <span class="dot"></span><span class="dot"></span><span class="dot"></span>
    </div>
  `;
}

function hidePopup() {
  popup.classList.remove('ai-vocab-visible');
  setTimeout(() => {
    if (!popup.classList.contains('ai-vocab-visible')) {
      popup.style.display = "none";
    }
  }, 160);
}

function positionPopup() {
  if (!lastSelectionRect) return;

  popup.style.display = "block";
  popup.classList.remove('ai-vocab-visible');

  const popupHeight = popup.offsetHeight;
  const popupWidth = popup.offsetWidth;
  
  // محاسبه موقعیت دقیق بالای متن انتخاب‌شده با احتساب ارتفاع جدید باکس
  let topPos = window.scrollY + lastSelectionRect.top - popupHeight - 10;
  let leftPos = window.scrollX + lastSelectionRect.left + (lastSelectionRect.width / 2) - (popupWidth / 2);

  // اگر بالای صفحه جا نشد، زیر متن نمایش داده شود
  if (topPos < window.scrollY) {
    topPos = window.scrollY + lastSelectionRect.bottom + 10;
  }

  popup.style.top = `${topPos}px`;
  popup.style.left = `${leftPos}px`;

  // اضافه کردن کلاس نمایش در فریم بعدی برای فعال شدن انیمیشن transition
  requestAnimationFrame(() => {
    popup.classList.add('ai-vocab-visible');
  });
}