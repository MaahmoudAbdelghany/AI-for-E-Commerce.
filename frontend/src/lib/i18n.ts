import type {
  BudgetValidationError,
  CountryCode,
  HealthStatus,
  MatchReasonCode,
  StoreFilter,
  TurnAction,
  TurnStatus,
  UiLanguage,
} from "@/lib/contracts";

export interface StarterPrompt {
  id: string;
  labelAr: string;
  labelEn: string;
  queryAr: string;
  queryEn: string;
}

export const STARTER_PROMPTS: Record<CountryCode, StarterPrompt[]> = {
  EG: [
    {
      id: "eg-anker-earbuds",
      labelAr: "سماعة بلوتوث أنكر",
      labelEn: "Anker earbuds",
      queryAr: "أفضل سماعة بلوتوث أنكر في مصر تحت 3500 جنيه",
      queryEn: "Best Anker wireless earbuds in Egypt under 3500 EGP",
    },
    {
      id: "eg-air-fryer",
      labelAr: "قلاية هوائية",
      labelEn: "Air fryer",
      queryAr: "أفضل قلاية هوائية عائلية في مصر من نون وأمازون",
      queryEn: "Best family air fryers in Egypt across Noon and Amazon",
    },
    {
      id: "eg-iphone-15",
      labelAr: "آيفون 15",
      labelEn: "iPhone 15",
      queryAr: "أفضل سعر لهاتف أبل آيفون 15 في مصر",
      queryEn: "Best Apple iPhone 15 deal in Egypt",
    },
  ],
  SA: [
    {
      id: "sa-anker-earbuds",
      labelAr: "سماعة بلوتوث أنكر",
      labelEn: "Anker earbuds",
      queryAr: "أفضل سماعة بلوتوث أنكر في السعودية تحت 300 ريال",
      queryEn: "Best Anker wireless earbuds in Saudi Arabia under 300 SAR",
    },
    {
      id: "sa-air-fryer",
      labelAr: "قلاية هوائية",
      labelEn: "Air fryer",
      queryAr: "قلاية هوائية فيليبس أو نينجا في السعودية",
      queryEn: "Best Philips and Ninja air fryers in Saudi Arabia",
    },
    {
      id: "sa-iphone-15",
      labelAr: "آيفون 15",
      labelEn: "iPhone 15",
      queryAr: "أفضل أسعار آيفون 15 في نون وأمازون السعودية",
      queryEn: "Best Apple iPhone 15 offers on Noon and Amazon SA",
    },
  ],
  AE: [
    {
      id: "ae-anker-earbuds",
      labelAr: "سماعة بلوتوث أنكر",
      labelEn: "Anker earbuds",
      queryAr: "أفضل سماعة بلوتوث أنكر في الإمارات تحت 300 درهم",
      queryEn: "Best Anker wireless earbuds in UAE under 300 AED",
    },
    {
      id: "ae-air-fryer",
      labelAr: "قلاية هوائية",
      labelEn: "Air fryer",
      queryAr: "أفضل قلاية هوائية في الإمارات على نون وأمازون",
      queryEn: "Top rated air fryers in UAE across Noon and Amazon",
    },
    {
      id: "ae-iphone-15",
      labelAr: "آيفون 15",
      labelEn: "iPhone 15",
      queryAr: "أفضل عرض آيفون 15 في الإمارات",
      queryEn: "Best Apple iPhone 15 offer in UAE",
    },
  ],
};

export const MATCH_REASON_LABELS: Record<MatchReasonCode, { ar: string; en: string }> = {
  best_overall_value: {
    ar: "أفضل قيمة إجمالية",
    en: "Best overall value",
  },
  lowest_price: {
    ar: "أقل سعر",
    en: "Lowest price",
  },
  top_bayesian_rating: {
    ar: "أعلى تقييم موثوق",
    en: "Top Bayesian rating",
  },
  high_review_confidence: {
    ar: "عدد مراجعات قوي",
    en: "High review confidence",
  },
  within_budget: {
    ar: "ضمن الميزانية",
    en: "Within budget",
  },
  unrated_fallback: {
    ar: "غير مُقيّم بعد",
    en: "Unrated fallback",
  },
  strong_value_runner_up: {
    ar: "بديل قوي للقيمة",
    en: "Strong runner-up",
  },
};

export const STORE_LABELS: Record<StoreFilter, { ar: string; en: string }> = {
  both: { ar: "الكل (نون وأمازون)", en: "Both (Noon & Amazon)" },
  noon: { ar: "نون", en: "Noon" },
  amazon: { ar: "أمازون", en: "Amazon" },
};

export function getMatchReasonLabel(code: string, language: UiLanguage): string {
  if (Object.prototype.hasOwnProperty.call(MATCH_REASON_LABELS, code)) {
    return MATCH_REASON_LABELS[code as MatchReasonCode][language];
  }
  return code;
}

export interface TranslationDictionary {
  brand: {
    title: string;
    subtitle: string;
    betaBadge: string;
    skipToMain: string;
  };
  shell: {
    controlsRegionLabel: string;
    marketLabel: string;
    storeLabel: string;
    budgetLabel: string;
    budgetPlaceholder: string;
    budgetClear: string;
    budgetHint: string;
    budgetErrors: Record<BudgetValidationError, string>;
    languageToggleLabel: string;
    switchToLanguageLabel: string;
    newChat: string;
    newChatAria: string;
    health: Record<HealthStatus, string> & { label: string; refreshAria: string };
    marketsFallbackNotice: string;
    workspaceSlotTitle: string;
    workspaceSlotDescription: string;
    workspaceSlotHint: string;
    stores: Record<StoreFilter, string>;
  };
  workspace: {
    modeToggleLabel: string;
    chatModeLabel: string;
    chatModeDesc: string;
    searchModeLabel: string;
    searchModeDesc: string;
    starterPromptsTitle: string;
    starterPromptsHint: string;
    chatThreadLabel: string;
    emptyChatTitle: string;
    emptyChatBody: string;
    userRoleLabel: string;
    assistantRoleLabel: string;
    loadingResponse: string;
    streamingProgressIntent: string;
    streamingProgressOffers: string;
    offersCountBadge: string;
    turnActions: Record<TurnAction, string>;
    turnStatuses: Record<TurnStatus, string>;
    feedback: {
      groupLabel: string;
      searchGroupLabel: string;
      thumbsUpLabel: string;
      thumbsDownLabel: string;
      errorText: string;
    };
    composer: {
      chatLabel: string;
      chatPlaceholder: string;
      searchLabel: string;
      searchPlaceholder: string;
      sendButton: string;
      searchButton: string;
      sendingButton: string;
      minRatingLabel: string;
      minRatingAny: string;
      includeAccessoriesLabel: string;
      compareSavedButton: string;
      compareSavedHint: string;
      compareSavedDefaultQuery: string;
      validationQueryRequired: string;
      validationQueryTooLong: string;
      validationQueryUnsafeChars: string;
      validationBudgetBlocked: string;
    };
    mobileQuickJump: {
      label: string;
      comparisonHeading: string;
    };
    comparison: {
      panelTitle: string;
      panelEmptyTitle: string;
      panelEmptyBody: string;
      offersFoundLabel: string;
      rankPrefix: string;
      valueScoreLabel: string;
      bayesianRatingLabel: string;
      rawRatingLabel: string;
      unratedBadge: string;
      openStoreCta: string;
      unavailableLinkCta: string;
      imageFallbackAlt: string;
      outOfStockBadge: string;
      lastUpdatedPrefix: string;
      dynamicPriceDisclaimer: string;
    };
    telemetry: {
      title: string;
      sourceSeed: string;
      sourceLive: string;
      sourceSaved: string;
      cacheHit: string;
      cacheMiss: string;
      llmCalls: string;
      latency: string;
      requestId: string;
      totalCandidates: string;
      filteredAccessories: string;
      filteredOutliers: string;
    };
    banners: {
      clarifyTitle: string;
      clarifyHint: string;
      offTopicTitle: string;
      offTopicHint: string;
      refusedTitle: string;
      refusedHint: string;
      redactedUserMessage: string;
      degradedTitle: string;
      degradedHint: string;
      degradedFallbackTitle: string;
      degradedFallbackHint: string;
      partialResultsTitle: string;
      partialResultsHint: string;
      noResultsTitle: string;
      noResultsHint: string;
      rateLimitTitle: string;
      rateLimitWithSeconds: string;
      rateLimitGeneric: string;
      dailyQuotaTitle: string;
      dailyQuotaHint: string;
      spendCapTitle: string;
      spendCapHint: string;
      sessionExpiredTitle: string;
      sessionExpiredHint: string;
      networkErrorTitle: string;
      networkErrorBody: string;
      retryButton: string;
    };
    matchReasons: Record<MatchReasonCode, string>;
  };
  legal: {
    footerRegionLabel: string;
    nonAffiliationBanner: string;
    privacyButton: string;
    termsButton: string;
    cookiesButton: string;
    contactButton: string;
    clearAllDataButton: string;
    clearAllDataAria: string;
    clearAllDataDone: string;
    modalTitle: string;
    modalCloseLabel: string;
    privacy: {
      heading: string;
      summary: string;
      sessionRetention: string;
      telemetryPrivacy: string;
      crossBorder: string;
      rightsAndDeletion: string;
    };
    terms: {
      heading: string;
      betaStatus: string;
      dynamicPrices: string;
      readOnlyAdvisor: string;
      nonAffiliation: string;
    };
    cookies: {
      heading: string;
      sessionCookie: string;
      betaCookie: string;
      localStorageNotice: string;
      noTrackingNotice: string;
    };
    contact: {
      heading: string;
      emailLabel: string;
      unconfiguredNotice: string;
      inAppFeedbackNote: string;
    };
  };
  betaGate: {
    badge: string;
    title: string;
    subtitle: string;
    inviteCodeLabel: string;
    inviteCodePlaceholder: string;
    acknowledgementLabel: string;
    disclosureSummary: string;
    submitButton: string;
    submittingButton: string;
    errorCodeRequired: string;
    errorAckRequired: string;
    errorInvalidCode: string;
    errorGeneric: string;
  };
}

const AR_DICTIONARY: TranslationDictionary = {
  brand: {
    title: "مساعد التسوق الذكي",
    subtitle: "مقارنة لأفضل 3 عروض من الكتالوج عبر نون وأمازون في مصر والسعودية والإمارات",
    betaBadge: "نسخة تجريبية",
    skipToMain: "انتقل إلى مساحة التسوق",
  },
  shell: {
    controlsRegionLabel: "إعدادات السوق والمتجر والميزانية",
    marketLabel: "السوق والعملة",
    storeLabel: "المتجر",
    budgetLabel: "أقصى ميزانية",
    budgetPlaceholder: "مثال: 3500",
    budgetClear: "مسح",
    budgetHint: "اختياري — بعملة السوق المختار (حتى 10,000,000)",
    budgetErrors: {
      invalid_number: "أدخل رقماً صحيحاً للميزانية بدون حروف أو رموز علمية.",
      non_positive: "يجب أن تكون الميزانية أكبر من صفر.",
      exceeds_max: "الحد الأقصى للميزانية المسموح به هو 10,000,000.",
    },
    languageToggleLabel: "تبديل اللغة",
    switchToLanguageLabel: "English (LTR)",
    newChat: "محادثة جديدة",
    newChatAria: "بدء محادثة جديدة لهذا السوق فقط",
    health: {
      label: "حالة الخدمة",
      checking: "جارٍ الفحص...",
      ok: "متصل",
      degraded: "تشغيل مقلّص",
      offline: "غير متصل",
      refreshAria: "تحديث حالة الخدمة",
    },
    marketsFallbackNotice: "تعذر تحديث قائمة الأسواق من الخادم؛ يتم عرض الأسواق الافتراضية محلياً.",
    workspaceSlotTitle: "مساحة المحادثة ومقارنة أفضل 3 عروض",
    workspaceSlotDescription:
      "تم تجهيز غلاف التطبيق العربي (RTL)، ومحددات السوق والمتجر والميزانية، ووكيل الاتصال الآمن بالخادم الخلفي.",
    workspaceSlotHint: "سيتم تفعيل وحدة المحادثة والبحث المباشر وبطاقات المقارنة في الميزة التالية.",
    stores: {
      both: "الكل (نون وأمازون)",
      noon: "نون",
      amazon: "أمازون",
    },
  },
  workspace: {
    modeToggleLabel: "وضع البحث والتسوق",
    chatModeLabel: "المساعد التفاعلي",
    chatModeDesc: "محادثة ذكية تفهم طلبك بالعربية أو الإنجليزية",
    searchModeLabel: "بحث مباشر (بدون LLM)",
    searchModeDesc: "ترتيب فوري حتمي بصفر استدعاءات للذكاء الاصطناعي",
    starterPromptsTitle: "اقتراحات سريعة لهذا السوق",
    starterPromptsHint: "اضغط على أي مثال للبدء فوراً:",
    chatThreadLabel: "سجل المحادثة",
    emptyChatTitle: "ابدأ بسؤال عن أي منتج",
    emptyChatBody:
      "اكتب اسم المنتج ومواصفاته أو اختر أحد الاقتراحات السريعة لعرض أفضل 3 عروض من الكتالوج.",
    userRoleLabel: "أنت",
    assistantRoleLabel: "المساعد",
    loadingResponse: "جارٍ البحث ومقارنة عروض الكتالوج...",
    streamingProgressIntent: "جارٍ تحليل طلبك والبحث في المتاجر...",
    streamingProgressOffers: "تم تجهيز العروض، جارٍ كتابة الملخص...",
    offersCountBadge: "عروض من الكتالوج",
    turnActions: {
      search: "بحث",
      compare: "مقارنة",
      clarify: "توضيح",
      off_topic: "خارج النطاق",
      refuse: "مرفوض",
    },
    turnStatuses: {
      ok: "مكتمل",
      clarify: "يحتاج توضيحاً",
      off_topic: "خارج نطاق التسوق",
      refused: "مرفوض أمنياً",
      degraded: "خدمة متأثرة",
    },
    feedback: {
      groupLabel: "تقييم الإجابة",
      searchGroupLabel: "تقييم نتائج البحث المباشر",
      thumbsUpLabel: "إجابة مفيدة",
      thumbsDownLabel: "إجابة غير مفيدة",
      errorText: "تعذر حفظ تقييمك الآن. يرجى المحاولة مرة أخرى.",
    },
    composer: {
      chatLabel: "رسالة البحث أو المقارنة",
      chatPlaceholder: "مثال: أريد سماعة بلوتوث أنكر ممتازة تحت الميزانية...",
      searchLabel: "كلمة البحث المباشر",
      searchPlaceholder: "مثال: Anker Soundcore أو قلاية هوائية...",
      sendButton: "إرسال",
      searchButton: "بحث مباشر",
      sendingButton: "جارٍ التنفيذ...",
      minRatingLabel: "الحد الأدنى للتقييم",
      minRatingAny: "أي تقييم",
      includeAccessoriesLabel: "تضمين الإكسسوارات والملحقات",
      compareSavedButton: "قارن أفضل العروض",
      compareSavedHint: "مقارنة جانبية سريعة للعروض المحفوظة حالياً",
      compareSavedDefaultQuery: "مقارنة العروض المحفوظة",
      validationQueryRequired: "يرجى إدخال اسم المنتج أو عبارة البحث قبل الإرسال.",
      validationQueryTooLong: "عبارة البحث يجب ألا تتجاوز 500 حرف.",
      validationQueryUnsafeChars: "عبارة البحث تحتوي على محارف تحكم غير مسموح بها.",
      validationBudgetBlocked: "صحح قيمة الميزانية أعلاه قبل إرسال الطلب.",
    },
    mobileQuickJump: {
      label: "الانتقال إلى جدول المقارنة",
      comparisonHeading: "أفضل العروض",
    },
    comparison: {
      panelTitle: "أفضل 3 عروض من الكتالوج",
      panelEmptyTitle: "لا توجد عروض معروضة بعد",
      panelEmptyBody:
        "عند إرسال طلبك أو إجراء بحث مباشر ستظهر هنا أفضل العروض من الكتالوج في نون وأمازون مرتبة حسب القيمة.",
      offersFoundLabel: "عروض معروضة",
      rankPrefix: "#",
      valueScoreLabel: "نقاط القيمة",
      bayesianRatingLabel: "التقييم الموزون (Bayesian)",
      rawRatingLabel: "تقييم المتجر",
      unratedBadge: "غير مُقيّم",
      openStoreCta: "عرض العرض في المتجر",
      unavailableLinkCta: "رابط غير متاح بأمان",
      imageFallbackAlt: "صورة غير متوفرة للمنتج",
      outOfStockBadge: "غير متوفر حالياً",
      lastUpdatedPrefix: "آخر تحديث:",
      dynamicPriceDisclaimer:
        "أداة مستقلة غير تابعة لشركة نون أو أمازون (بدون روابط عمولة). الأسعار والتوافر والتقييمات لقطات متغيرة — تحقق دائماً من السعر النهائي في صفحة الدفع بالمتجر. المساعد للعرض فقط ولا يقبل المدفوعات أو البيانات الحساسة.",
    },
    telemetry: {
      title: "بيانات المصدر والتكلفة",
      sourceSeed: "بيانات تجريبية",
      sourceLive: "بحث مباشر",
      sourceSaved: "مقارنة عروض محفوظة",
      cacheHit: "من الذاكرة المؤقتة",
      cacheMiss: "استعلام جديد",
      llmCalls: "استدعاءات LLM",
      latency: "الاستجابة",
      requestId: "معرّف الطلب",
      totalCandidates: "إجمالي المرشحين",
      filteredAccessories: "ملحقات مستبعدة",
      filteredOutliers: "أسعار شاذة مستبعدة",
    },
    banners: {
      clarifyTitle: "نحتاج مزيداً من التفاصيل",
      clarifyHint: "أضف اسم المنتج أو الفئة لنبحث لك عن أفضل العروض من الكتالوج.",
      offTopicTitle: "الطلب خارج نطاق التسوق",
      offTopicHint: "يمكنني مساعدتك فقط في البحث ومقارنة المنتجات على نون وأمازون.",
      refusedTitle: "تم حجب الإدخال لحماية الأمان والخصوصية",
      refusedHint: "لا ترسل أرقام بطاقات بنكية أو كلمات مرور أو أرقام هوية؛ اكتب اسم المنتج فقط.",
      redactedUserMessage: "[رسالة محجوبة لحماية الخصوصية]",
      degradedTitle: "تعذر جلب عروض جديدة مؤقتاً",
      degradedHint: "خدمة مزود العروض متأثرة حالياً؛ يمكنك إعادة المحاولة بعد قليل.",
      degradedFallbackTitle: "تم تفعيل الوضع الاحتياطي الذكي",
      degradedFallbackHint:
        "تمت معالجة الطلب عبر القواعد البديلة مؤقتاً بسبب تأثر مزود الذكاء الاصطناعي؛ العروض المعروضة أدناه مأخوذة من الكتالوج.",
      partialResultsTitle: "نتائج جزئية من الكتالوج (أقل من 3 عروض)",
      partialResultsHint: "نلتزم بعرض العروض الحقيقية المؤهلة فقط دون اختلاق نتائج إضافية.",
      noResultsTitle: "لا توجد عروض مطابقة حالياً",
      noResultsHint: "جرّب توسيع المتجر إلى (الكل) أو رفع الحد الأقصى للميزانية أو تعديل البحث.",
      rateLimitTitle: "تم تجاوز الحد المؤقت للطلبات (429)",
      rateLimitWithSeconds: "يرجى الانتظار {seconds} ثانية ثم إعادة المحاولة.",
      rateLimitGeneric: "يرجى الانتظار لحظات ثم إعادة المحاولة.",
      dailyQuotaTitle: "وصلت للحد اليومي من الرسائل، جرّب تاني بكرة (429)",
      dailyQuotaHint: "يتم تجديد الحصة اليومية تلقائياً عند منتصف الليل بتوقيت UTC.",
      spendCapTitle: "الوضع التوفيري المؤقت (بيانات محفوظة فقط)",
      spendCapHint: "نعمل حالياً في الوضع المخفّض لتوفير التكلفة؛ قد تظهر النتائج المحفوظة فقط.",
      sessionExpiredTitle: "انتهت صلاحية الجلسة أو تعذّر التحقق منها (401)",
      sessionExpiredHint: "تم مسح الجلسة السابقة. اضغط إعادة المحاولة لبدء جلسة جديدة بأمان.",
      networkErrorTitle: "تعذر الاتصال بالخادم (503)",
      networkErrorBody: "الخادم الخلفي غير متاح حالياً أو انتهت مهلة الاتصال.",
      retryButton: "إعادة المحاولة",
    },
    matchReasons: {
      best_overall_value: MATCH_REASON_LABELS.best_overall_value.ar,
      lowest_price: MATCH_REASON_LABELS.lowest_price.ar,
      top_bayesian_rating: MATCH_REASON_LABELS.top_bayesian_rating.ar,
      high_review_confidence: MATCH_REASON_LABELS.high_review_confidence.ar,
      within_budget: MATCH_REASON_LABELS.within_budget.ar,
      unrated_fallback: MATCH_REASON_LABELS.unrated_fallback.ar,
      strong_value_runner_up: MATCH_REASON_LABELS.strong_value_runner_up.ar,
    },
  },
  legal: {
    footerRegionLabel: "إشعارات الخصوصية والشروط وعدم الانتماء",
    nonAffiliationBanner:
      "أداة مستقلة في نسخة تجريبية مغلقة — غير تابعة لشركة نون أو أمازون ولا تحتوي على روابط عمولة. الأسعار والتوافر متغيرة عند المتجر.",
    privacyButton: "الخصوصية ومعالجة البيانات",
    termsButton: "الشروط وإخلاء المسؤولية",
    cookiesButton: "ملفات تعريف الارتباط والتخزين المحلي",
    contactButton: "الدعم وحقوق البيانات",
    clearAllDataButton: "مسح بيانات جميع الأسواق",
    clearAllDataAria: "حذف جميع بيانات المحادثات والجلسات في مصر والسعودية والإمارات",
    clearAllDataDone: "تم مسح جميع البيانات المحلية وجلسات الأسواق الثلاثة.",
    modalTitle: "إشعارات النسخة التجريبية والخصوصية",
    modalCloseLabel: "إغلاق نافذة الإشعارات القانونية",
    privacy: {
      heading: "إشعار الخصوصية والمعالجة العابرة للحدود",
      summary:
        "تعمل هذه الخدمة بجلسات مجهولة الهوية دون إنشاء حسابات أو جمع بيانات دفع أو هوية شخصية (ممنوع إدخال أرقام البطاقات أو كلمات المرور أو أرقام الهوية).",
      sessionRetention:
        "يتم حفظ حالة الجلسة على الخادم لكل سوق لمدة أقصاها 24 ساعة ثم تنتهي تلقائياً، كما تنتهي السجلات المحفوظة في متصفحك تلقائياً بعد 24 ساعة.",
      telemetryPrivacy:
        "يتم تمويه معرّفات الجلسات وعناوين الشبكة المستخدمة في قياس الأداء وحدود الاستخدام عبر توقيع تشفيري (HMAC) قبل التخزين أو التسجيل.",
      crossBorder:
        "قد تتم معالجة استعلامات التسوق غير الحساسة عبر مزودي البحث والذكاء الاصطناعي والمراقبة المستضافين خارج بلدك (الولايات المتحدة والاتحاد الأوروبي وخدمات AWS السحابية).",
      rightsAndDeletion:
        "يمكنك في أي وقت مسح جميع محادثاتك المحلية وإرسال طلب حذف فوري لجلسات جميع الأسواق عبر زر «مسح بيانات جميع الأسواق».",
    },
    terms: {
      heading: "شروط النسخة التجريبية وإخلاء مسؤولية الأسعار والذكاء الاصطناعي",
      betaStatus:
        "هذه الخدمة نسخة تجريبية مغلقة مخصصة للمقارنة الاسترشادية فقط وتخضع لحدود استخدام وميزانية تشغيل يومية.",
      dynamicPrices:
        "الأسعار والتقييمات وتوافر المنتجات المعروضة هي لقطات من الكتالوج وقد تتغير في أي لحظة على نون أو أمازون؛ السعر المعتمد هو سعر صفحة الدفع في المتجر.",
      readOnlyAdvisor:
        "المساعد يعمل بوضع القراءة فقط: لا يُنفّذ عمليات شراء، ولا يقبل مدفوعات، ولا يقدّم استشارات طبية أو مالية أو قانونية.",
      nonAffiliation:
        "هذه الأداة مستقلة تماماً وليست تابعة أو معتمدة من نون أو أمازون، ولا نستخدم أي روابط إحالة أو عمولة.",
    },
    cookies: {
      heading: "إشعار ملفات تعريف الارتباط والتخزين المحلي",
      sessionCookie:
        "ملف الارتباط الضروري commerce_ai_sessions (محمي بخصائص HttpOnly و SameSite=Lax لمدة 24 ساعة) يُستخدم فقط لربط جلستك المجهولة بكل سوق بأمان.",
      betaCookie:
        "ملف الارتباط commerce_ai_beta_access (محمي بخصائص HttpOnly و SameSite=Lax لمدة 7 أيام عند تفعيل بوابة الدعوة) يُستخدم للتحقق من صلاحية دخول النسخة التجريبية.",
      localStorageNotice:
        "يُستخدم التخزين المحلي للمتصفح (localStorage) لحفظ تفضيلات اللغة والسوق والمتجر وسجل المحادثة المؤقت لمدة أقصاها 24 ساعة مع حذف تلقائي عند انتهاء الصلاحية.",
      noTrackingNotice:
        "لا نستخدم أي ملفات ارتباط إعلانية أو أدوات تتبع خارجية من أطراف ثالثة.",
    },
    contact: {
      heading: "التواصل للدعم وطلبات حقوق البيانات",
      emailLabel: "بريد الدعم وحقوق الخصوصية:",
      unconfiguredNotice:
        "تواصل مع مسؤول النسخة التجريبية عبر القناة المعتمدة لدعوتك لأي استفسارات تتعلق بالدعم أو حقوق البيانات (يمكن ضبط البريد عبر NEXT_PUBLIC_SUPPORT_EMAIL).",
      inAppFeedbackNote:
        "يمكنك أيضاً تقييم أي رد في المحادثة أو البحث المباشر باستخدام أزرار الإعجاب وعدم الإعجاب دون إرسال بيانات شخصية.",
    },
  },
  betaGate: {
    badge: "نسخة تجريبية مغلقة",
    title: "أدخل رمز الدعوة للمتابعة",
    subtitle:
      "هذه النسخة التجريبية المغلقة مخصصة للمدعوين فقط. يرجى إدخال رمز الدعوة والموافقة على إشعار الاستخدام التجريبي.",
    inviteCodeLabel: "رمز الدعوة",
    inviteCodePlaceholder: "أدخل رمز الدعوة الخاص بك",
    acknowledgementLabel:
      "أقرّ بأن هذه نسخة تجريبية مستقلة غير تابعة لنون أو أمازون، وأن الأسعار متغيرة في المتجر، وأن المساعد للقراءة فقط ولن أرسل بيانات شخصية أو بطاقات دفع، وأوافق على إشعار الخصوصية وملفات الارتباط الضرورية.",
    disclosureSummary:
      "نستخدم ملف ارتباط ضروري (HttpOnly) للتحقق من الدعوة وجلسات مجهولة لمدة 24 ساعة بدون تتبع إعلاني.",
    submitButton: "تفعيل الدخول التجريبي",
    submittingButton: "جارٍ التحقق...",
    errorCodeRequired: "يرجى إدخال رمز الدعوة أولاً.",
    errorAckRequired: "يرجى الموافقة على إشعار النسخة التجريبية قبل المتابعة.",
    errorInvalidCode: "رمز الدعوة غير صحيح أو منتهي الصلاحية.",
    errorGeneric: "تعذر التحقق من رمز الدعوة حالياً. يرجى المحاولة مرة أخرى.",
  },
};

const EN_DICTIONARY: TranslationDictionary = {
  brand: {
    title: "Smart Shopping Advisor",
    subtitle: "Top-3 catalog matches across Noon & Amazon in Egypt, Saudi Arabia, and UAE",
    betaBadge: "BETA",
    skipToMain: "Skip to shopping workspace",
  },
  shell: {
    controlsRegionLabel: "Market, store, and budget controls",
    marketLabel: "Market & Currency",
    storeLabel: "Store",
    budgetLabel: "Max Budget",
    budgetPlaceholder: "e.g. 3500",
    budgetClear: "Clear",
    budgetHint: "Optional — in active market currency (up to 10,000,000)",
    budgetErrors: {
      invalid_number: "Enter a valid decimal number without letters or scientific notation.",
      non_positive: "Budget must be greater than 0.",
      exceeds_max: "Maximum allowed budget is 10,000,000.",
    },
    languageToggleLabel: "Switch language",
    switchToLanguageLabel: "العربية (RTL)",
    newChat: "New Chat",
    newChatAria: "Start a new chat for the active market only",
    health: {
      label: "Service Status",
      checking: "Checking...",
      ok: "Connected",
      degraded: "Degraded",
      offline: "Offline",
      refreshAria: "Refresh service status",
    },
    marketsFallbackNotice: "Could not refresh markets from backend; using built-in market defaults.",
    workspaceSlotTitle: "Chat & Top-3 Product Comparison Workspace",
    workspaceSlotDescription:
      "Arabic-first RTL shell, market/store/budget selectors, and runtime same-origin backend proxy are ready.",
    workspaceSlotHint: "Interactive chat, zero-LLM search, and Top-3 comparison cards attach in Feature 3.2.",
    stores: {
      both: "Both (Noon & Amazon)",
      noon: "Noon",
      amazon: "Amazon",
    },
  },
  workspace: {
    modeToggleLabel: "Shopping Mode",
    chatModeLabel: "Conversational Assistant",
    chatModeDesc: "Bilingual AI assistant for guided search & follow-ups",
    searchModeLabel: "Zero-LLM Direct Search",
    searchModeDesc: "Deterministic ranking with 0 LLM calls",
    starterPromptsTitle: "Quick Prompts for This Market",
    starterPromptsHint: "Click an example query to start immediately:",
    chatThreadLabel: "Conversation History",
    emptyChatTitle: "Ask about any product",
    emptyChatBody:
      "Enter a product name and budget or pick a quick starter prompt to inspect Top-3 catalog matches.",
    userRoleLabel: "You",
    assistantRoleLabel: "Advisor",
    loadingResponse: "Searching and ranking catalog matches...",
    streamingProgressIntent: "Understanding your request and checking stores...",
    streamingProgressOffers: "Offers loaded, preparing summary...",
    offersCountBadge: "catalog matches",
    turnActions: {
      search: "Search",
      compare: "Compare",
      clarify: "Clarify",
      off_topic: "Off-topic",
      refuse: "Refused",
    },
    turnStatuses: {
      ok: "OK",
      clarify: "Needs clarification",
      off_topic: "Off-topic",
      refused: "Refused",
      degraded: "Degraded",
    },
    feedback: {
      groupLabel: "Rate this response",
      searchGroupLabel: "Rate these direct search results",
      thumbsUpLabel: "Helpful response",
      thumbsDownLabel: "Unhelpful response",
      errorText: "Could not save your rating right now. Please try again.",
    },
    composer: {
      chatLabel: "Shopping message",
      chatPlaceholder: "e.g. Best Anker earbuds under budget...",
      searchLabel: "Direct search query",
      searchPlaceholder: "e.g. Anker Soundcore or air fryer...",
      sendButton: "Send",
      searchButton: "Direct Search",
      sendingButton: "Working...",
      minRatingLabel: "Minimum Rating",
      minRatingAny: "Any rating",
      includeAccessoriesLabel: "Include accessories & parts",
      compareSavedButton: "Compare Saved Offers",
      compareSavedHint: "Side-by-side comparison of currently saved offers",
      compareSavedDefaultQuery: "Compare saved offers",
      validationQueryRequired: "Please enter a product name or search query first.",
      validationQueryTooLong: "Search query must be 500 characters or fewer.",
      validationQueryUnsafeChars: "Search query contains disallowed control characters.",
      validationBudgetBlocked: "Fix the budget cap error above before submitting.",
    },
    mobileQuickJump: {
      label: "Jump to Top-3 Comparison",
      comparisonHeading: "Top Offers",
    },
    comparison: {
      panelTitle: "Top-3 Catalog Matches",
      panelEmptyTitle: "No offers displayed yet",
      panelEmptyBody:
        "Submit a chat query or direct search to compare Noon and Amazon catalog matches ranked by value.",
      offersFoundLabel: "offers shown",
      rankPrefix: "#",
      valueScoreLabel: "Value Score",
      bayesianRatingLabel: "Bayesian Rating",
      rawRatingLabel: "Store Rating",
      unratedBadge: "Unrated",
      openStoreCta: "View Offer on Store",
      unavailableLinkCta: "Safe link unavailable",
      imageFallbackAlt: "Product image unavailable",
      outOfStockBadge: "Out of stock",
      lastUpdatedPrefix: "Last updated:",
      dynamicPriceDisclaimer:
        "Independent tool — not affiliated with Noon or Amazon (no affiliate links). Prices, stock, and ratings change dynamically — always verify the final price at merchant checkout. Read-only AI advisor; never accepts payments or sensitive PII.",
    },
    telemetry: {
      title: "Provenance & Cost Telemetry",
      sourceSeed: "Seed Demo",
      sourceLive: "Live Search",
      sourceSaved: "Saved Offer Comparison",
      cacheHit: "Cache Hit",
      cacheMiss: "Cache Miss",
      llmCalls: "LLM Calls",
      latency: "Latency",
      requestId: "Request ID",
      totalCandidates: "Total Candidates",
      filteredAccessories: "Accessories Filtered",
      filteredOutliers: "Outliers Filtered",
    },
    banners: {
      clarifyTitle: "More details needed",
      clarifyHint: "Specify a product name or category so we can fetch catalog matches.",
      offTopicTitle: "Request is outside shopping scope",
      offTopicHint: "I can only assist with searching and comparing products on Noon and Amazon.",
      refusedTitle: "Input blocked by safety & privacy guardrails",
      refusedHint: "Do not submit payment card numbers, passwords, or IDs; share product queries only.",
      redactedUserMessage: "[Redacted sensitive input]",
      degradedTitle: "Catalog service temporarily degraded",
      degradedHint: "Upstream offer retrieval is unavailable right now; please retry shortly.",
      degradedFallbackTitle: "Fallback mode active",
      degradedFallbackHint:
        "Rule-based fallback was used temporarily due to AI provider degradation; the catalog matches shown below remain live or cached offers.",
      partialResultsTitle: "Partial catalog matches (fewer than 3 offers)",
      partialResultsHint: "Only genuine qualifying offers are displayed, with zero fabricated cards.",
      noResultsTitle: "No qualifying offers found",
      noResultsHint: "Try broadening the store filter to Both, raising Max Budget, or adjusting the query.",
      rateLimitTitle: "Rate limit exceeded (429)",
      rateLimitWithSeconds: "Please wait {seconds} seconds before retrying.",
      rateLimitGeneric: "Please wait a moment before retrying.",
      dailyQuotaTitle: "Daily message limit reached — please try again tomorrow (429)",
      dailyQuotaHint: "Your daily quota resets automatically at midnight UTC.",
      spendCapTitle: "Low-cost cached mode active",
      spendCapHint:
        "Live AI and fresh search calls are paused under today's spend cap; cached results remain available.",
      sessionExpiredTitle: "Session expired or invalid (401)",
      sessionExpiredHint:
        "The stale session token was cleared. Click Retry to start a fresh session.",
      networkErrorTitle: "Backend service unreachable (503)",
      networkErrorBody: "The backend API is currently offline or timed out.",
      retryButton: "Retry",
    },
    matchReasons: {
      best_overall_value: MATCH_REASON_LABELS.best_overall_value.en,
      lowest_price: MATCH_REASON_LABELS.lowest_price.en,
      top_bayesian_rating: MATCH_REASON_LABELS.top_bayesian_rating.en,
      high_review_confidence: MATCH_REASON_LABELS.high_review_confidence.en,
      within_budget: MATCH_REASON_LABELS.within_budget.en,
      unrated_fallback: MATCH_REASON_LABELS.unrated_fallback.en,
      strong_value_runner_up: MATCH_REASON_LABELS.strong_value_runner_up.en,
    },
  },
  legal: {
    footerRegionLabel: "Privacy, terms, and non-affiliation notices",
    nonAffiliationBanner:
      "Independent closed-beta tool — not affiliated with Noon or Amazon; no affiliate links. Prices and stock change dynamically at store checkout.",
    privacyButton: "Privacy & Data",
    termsButton: "Terms & Disclaimers",
    cookiesButton: "Cookies & Storage",
    contactButton: "Support & Data Rights",
    clearAllDataButton: "Clear All Markets Data",
    clearAllDataAria: "Delete all local history and server sessions across EG, SA, and AE",
    clearAllDataDone: "All local data and server sessions across EG, SA, and AE have been cleared.",
    modalTitle: "Closed-Beta Privacy & Legal Disclosures",
    modalCloseLabel: "Close legal disclosures dialog",
    privacy: {
      heading: "Privacy & Cross-Border Processing Notice",
      summary:
        "This service uses anonymous per-market sessions without accounts and never accepts payment cards, passwords, or national IDs.",
      sessionRetention:
        "Server-side session state expires automatically after 24 hours, and browser localStorage chat history enforces a matching 24-hour TTL.",
      telemetryPrivacy:
        "Session identifiers and client network addresses used for telemetry, rate limits, and daily quotas are obfuscated with keyed HMAC.",
      crossBorder:
        "Non-sensitive product queries may be processed cross-border by AI, catalog search, observability, and cloud infrastructure providers in the US, EU, and AWS regions.",
      rightsAndDeletion:
        "You can erase all browser history and trigger immediate server-side deletion across all markets at any time using \"Clear All Markets Data\".",
    },
    terms: {
      heading: "Closed-Beta Terms, Dynamic Prices & Read-Only AI Disclaimers",
      betaStatus:
        "This is an invite-only closed-beta advisor provided for informational comparison subject to daily usage and budget caps.",
      dynamicPrices:
        "Prices, stock status, and ratings are catalog snapshots that change dynamically on Noon and Amazon — merchant checkout is always authoritative.",
      readOnlyAdvisor:
        "This assistant is strictly read-only: it never executes purchases, accepts payments, or provides medical, legal, or financial advice.",
      nonAffiliation:
        "Independent tool — not affiliated with or endorsed by Noon or Amazon, and zero affiliate tracking links are used.",
    },
    cookies: {
      heading: "Cookies & Browser Local Storage Notice",
      sessionCookie:
        "Strictly necessary HttpOnly cookie commerce_ai_sessions (SameSite=Lax, 24h TTL) binds your anonymous session per market.",
      betaCookie:
        "Strictly necessary HttpOnly cookie commerce_ai_beta_access (SameSite=Lax, 7-day TTL when beta gate is active) verifies your closed-beta invite.",
      localStorageNotice:
        "Browser localStorage stores UI preferences (commerce_ai.prefs.v1) and temporary per-market chat/comparison history (commerce_ai.market_sessions.v1) with automatic 24-hour expiration.",
      noTrackingNotice:
        "No advertising, behavioral profiling, or third-party tracking cookies are used.",
    },
    contact: {
      heading: "Support & Data-Rights Contact",
      emailLabel: "Support & privacy email:",
      unconfiguredNotice:
        "Reach out to the closed-beta coordinator via your invitation channel for support or data-rights inquiries (configurable via NEXT_PUBLIC_SUPPORT_EMAIL).",
      inAppFeedbackNote:
        "You can also use the in-app thumbs up/down feedback controls on Chat and Direct Search results without submitting personal information.",
    },
  },
  betaGate: {
    badge: "Closed Beta",
    title: "Enter Your Invite Code to Continue",
    subtitle:
      "This closed beta is invite-only. Enter your invite code and confirm the beta usage acknowledgement to unlock the advisor.",
    inviteCodeLabel: "Invite Code",
    inviteCodePlaceholder: "Enter your invite code",
    acknowledgementLabel:
      "I acknowledge this is an independent closed-beta advisor not affiliated with Noon or Amazon, prices change dynamically at checkout, the assistant is read-only and accepts no PII/payments, and I accept the Privacy and strictly necessary Cookie notice.",
    disclosureSummary:
      "Uses a strictly necessary HttpOnly invite cookie and anonymous 24h sessions with zero advertising trackers.",
    submitButton: "Unlock Closed Beta",
    submittingButton: "Verifying...",
    errorCodeRequired: "Please enter your invite code first.",
    errorAckRequired: "Please confirm the closed-beta acknowledgement before continuing.",
    errorInvalidCode: "The invite code is invalid or expired.",
    errorGeneric: "Could not verify your invite code right now. Please try again.",
  },
};

export function getDictionary(language: UiLanguage): TranslationDictionary {
  return language === "ar" ? AR_DICTIONARY : EN_DICTIONARY;
}
