const GEMINI_API_KEY = "YOUR_API_KEY_HERE"; // جایگزین با کلید API واقعی خود

chrome.runtime.onMessage.addListener(async (request, sender, sendResponse) => {
  if (request.action === "FETCH_MEANING") {
    const selectedText = request.word;
    
    // خواندن پرامپت شخصی‌سازی شده از حافظه
    chrome.storage.local.get(['customPrompt'], async (result) => {
      const defaultPrompt = `تو یک دیکشنری هوشمند هستی. کلمه یا عبارت "{text}" را بررسی کن. فقط یک JSON معتبر برگردان شامل دو کلید: "meaning" (معنی فارسی روان) و "example" (یک مثال کوتاه انگلیسی). هیچ متن اضافه یا قالب‌بندی مارک‌داون مثل \`\`\`json در جواب نباشد.`;
      
      let promptTemplate = result.customPrompt || defaultPrompt;
      
      // جایگزینی کلمه انتخابی کاربر به جای عبارت {text} در پرامپت
      let finalPrompt = promptTemplate.replace("{text}", selectedText);

      try {
        const response = await fetch(`https://generativelanguage.googleapis.com/v1beta/models/gemini-3.5-flash-lite:generateContent?key=${GEMINI_API_KEY}`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            contents: [{ parts: [{ text: finalPrompt }] }]
          })
        });

        const data = await response.json();
        
        if (!data.candidates || data.candidates.length === 0) {
          throw new Error("پاسخ نامعتبر از API");
        }

        let aiResponseText = data.candidates[0].content.parts[0].text;
        aiResponseText = aiResponseText.replace(/```json/i, '').replace(/```/g, '').trim();
        
        const parsedResult = JSON.parse(aiResponseText);

        chrome.tabs.sendMessage(sender.tab.id, {
          action: "SHOW_RESULT",
          data: {
            meaning: parsedResult.meaning,
            example: parsedResult.example
          }
        });
        
      } catch (error) {
        console.error("خطا:", error);
        chrome.tabs.sendMessage(sender.tab.id, {
          action: "SHOW_RESULT",
          data: { 
            meaning: "❌ خطا در پردازش پاسخ هوش مصنوعی", 
            example: "" 
          }
        });
      }
    });
  }
});