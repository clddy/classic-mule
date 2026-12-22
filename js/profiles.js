// 프로필 디렉토리 — 제출·관리·목록 (작업 H, 2026-08-20)
//
// 개인정보는 이 저장소에 저장되지 않는다. 전부 Worker(KV)에만 있고 여기서는 오갈 뿐이다.
// 확인 코드(토큰)는 제출 응답에 한 번만 실려 오며 localStorage 에도 남기지 않는다 —
// 저장해 두면 그 기기를 쓰는 다른 사람이 남의 프로필을 지울 수 있게 된다.
(function () {
  "use strict";
  var API = "https://podium-feedback.ohmjin314.workers.dev";
  var REGIONS = ["서울", "부산", "대구", "인천", "대전", "울산", "세종", "경기",
    "강원", "충북", "충남", "전북", "광주·전남", "경북", "경남", "제주"];

  function $(s, r) { return (r || document).querySelector(s); }

  function esc(v) {
    return String(v == null ? "" : v).replace(/[&<>"']/g, function (c) {
      return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c];
    });
  }

  function fillRegions(sel, cur) {
    if (!sel) return;
    if (!sel.querySelector('option[value=""]')) {
      sel.insertAdjacentHTML("beforeend", '<option value="">고르세요</option>');
    }
    REGIONS.forEach(function (r) {
      var o = document.createElement("option");
      o.value = r;
      o.textContent = r;
      if (r === cur) o.selected = true;
      sel.appendChild(o);
    });
  }

  function post(path, body) {
    return fetch(API + path, {
      method: "POST",
      headers: { "Content-Type": "application/json; charset=utf-8" },
      body: JSON.stringify(body)
    }).then(function (r) {
      return r.json().catch(function () { return { ok: false }; });
    });
  }

  function say(el, msg, bad) {
    if (!el) return;
    el.textContent = msg || "";
    el.style.color = bad ? "#8c2f2f" : "#3f6b3f";
  }

  function values(form) {
    var o = {};
    Array.prototype.forEach.call(form.elements, function (el) {
      if (!el.name) return;
      o[el.name] = el.type === "checkbox" ? el.checked : el.value;
    });
    return o;
  }

  // 남은 분량을 눈으로 보게 — 100자·500자 상한이 있는 칸들
  function wireCounters(root) {
    var scope = root || document;
    Array.prototype.forEach.call(scope.querySelectorAll(".pf-count"), function (c) {
      var f = scope.querySelector('[name="' + c.getAttribute("data-for") + '"]');
      if (!f) return;
      var max = f.getAttribute("maxlength") || "";
      var upd = function () { c.textContent = f.value.length + "/" + max; };
      f.addEventListener("input", upd);
      upd();
    });
  }


  // 영상 파일 올리기 — 프로필을 먼저 만들고, 받은 확인 코드로 파일을 올린다.
  // 한 번에 보내지 않는 이유: 영상 바이트와 폼 값을 같은 요청에 담으면 multipart 를
  // 파싱해야 하는데, 100MB 짜리를 메모리에 올려 쪼개는 셈이 된다. 파일은 그대로 흘려보내고
  // 본인 확인만 헤더로 싣는 편이 가볍고 안전하다 (2026-08-20).
  var VIDEO_MAX = 100 * 1024 * 1024;
  function uploadVideo(file, cred, onProgress) {
    if (!file) return Promise.resolve({ ok: true, skipped: true });
    if (file.size > VIDEO_MAX) {
      return Promise.resolve({ ok: false, error: "영상은 100MB 까지 올릴 수 있습니다" });
    }
    return new Promise(function (resolve) {
      var xhr = new XMLHttpRequest();          // fetch 로는 업로드 진행률을 볼 수 없다
      xhr.open("PUT", API + "/api/profile/video");
      xhr.setRequestHeader("Content-Type", file.type || "video/mp4");
      xhr.setRequestHeader("X-Profile-Id", cred.id);
      xhr.setRequestHeader("X-Profile-Token", cred.token);
      xhr.upload.onprogress = function (e) {
        if (e.lengthComputable && onProgress) onProgress(Math.round(e.loaded / e.total * 100));
      };
      xhr.onload = function () {
        var d = {};
        try { d = JSON.parse(xhr.responseText); } catch (e) { /* 형식 밖 응답 */ }
        resolve(d.ok ? d : { ok: false, error: d.error || ("업로드 실패 (" + xhr.status + ")") });
      };
      xhr.onerror = function () { resolve({ ok: false, error: "업로드 중 연결이 끊겼습니다" }); };
      xhr.send(file);
    });
  }

  // ---- 임시 저장 (2026-12-21 사용자 지시) ----
  // '임시 저장'을 누르면 이 기기(localStorage)에 저장하고 음악인 목록으로 돌아간다. 다시 등록 페이지를 열면
  // 저장본을 채워 넣는다. 서버에는 아무것도 안 보낸다. 영상 파일·동의 체크는 저장하지 않는다
  // (파일은 브라우저가 다시 넣어 주지 못하고, 동의는 보낼 때 본인이 다시 해야 한다). 등록되면 지운다.
  var DRAFT_KEY = "podium_profile_draft_v1";
  var DRAFT_FIELDS = ["name", "inst", "region", "intro", "career", "available", "video", "contact", "phone"];
  function loadDraft() {
    try { return JSON.parse(localStorage.getItem(DRAFT_KEY) || "null"); } catch (e) { return null; }
  }
  function removeDraft() { try { localStorage.removeItem(DRAFT_KEY); } catch (e) {} }
  function draftWhen(t) {
    var d = new Date(t), hm = d.toTimeString().slice(0, 5);
    return d.toDateString() === new Date().toDateString() ? hm : (d.getMonth() + 1) + "월 " + d.getDate() + "일 " + hm;
  }
  function initDraft(form) {
    var saveBtn = $("#pf-draft-save"), note = $("#pf-draft-note");
    if (saveBtn) saveBtn.addEventListener("click", function () {
      var vals = {}, any = false;
      DRAFT_FIELDS.forEach(function (k) {
        var el = form.querySelector('[name="' + k + '"]');
        vals[k] = el ? el.value : "";
        if (vals[k].trim()) any = true;
      });
      var fileEl = $("#pf-video-file");
      if (!any) { say($("#pf-msg"), "저장할 내용이 없습니다.", true); return; }
      try {
        localStorage.setItem(DRAFT_KEY, JSON.stringify({ vals: vals, savedAt: Date.now(),
          hadFile: !!(fileEl && fileEl.files && fileEl.files[0]) }));
      } catch (e) { say($("#pf-msg"), "이 브라우저에서는 임시 저장을 할 수 없습니다.", true); return; }
      location.href = "profiles.html";
    });
    var d = loadDraft();
    if (!d || !d.vals) return;
    DRAFT_FIELDS.forEach(function (k) {
      var el = form.querySelector('[name="' + k + '"]');
      if (el && d.vals[k] != null) { el.value = d.vals[k]; el.dispatchEvent(new Event("input", { bubbles: true })); }
    });
    if (note) {
      note.innerHTML = "<b>임시 저장한 내용을 불러왔어요</b> (" + esc(draftWhen(d.savedAt)) + " 저장)" +
        (d.hadFile ? "<br>영상 파일은 저장되지 않아요 — 다시 골라 주세요." : "") +
        ' <button type="button" class="btn-ghost" id="pf-draft-del" style="padding:2px 8px;font-size:0.82rem">지우고 새로 쓰기</button>';
      note.hidden = false;
      $("#pf-draft-del").addEventListener("click", function () {
        removeDraft(); form.reset();
        Array.prototype.forEach.call(form.querySelectorAll("input,textarea"), function (el) {
          el.dispatchEvent(new Event("input", { bubbles: true }));
        });
        note.hidden = true;
      });
    }
  }

  // ---- 제출 폼 ----
  function initSubmit() {
    var form = $("#pf-form");
    if (!form) return;
    fillRegions(form.querySelector('[name="region"]'));
    wireCounters(form.parentNode);
    initDraft(form);
    form.addEventListener("submit", function (e) {
      e.preventDefault();
      var btn = $("#pf-submit");
      var msg = $("#pf-msg");
      say(msg, "");
      var v = values(form);
      if (!v.consent) {
        say(msg, "공개 게시 동의가 필요합니다.", true);
        return;
      }
      btn.disabled = true;
      btn.textContent = "보내는 중…";
      post("/api/profile", v).then(function (d) {
        btn.disabled = false;
        btn.textContent = "등록 신청";
        if (!d.ok) {
          say(msg, d.error || "등록에 실패했습니다.", true);
          return;
        }
        var fileEl = $("#pf-video-file");
        var file = fileEl && fileEl.files && fileEl.files[0];
        removeDraft();   // 접수됐으니 임시 저장본은 필요 없다
        var draftNote = $("#pf-draft-note");
        if (draftNote) draftNote.hidden = true;
        var finish = function () {
          form.hidden = true;
          var done = $("#pf-done");
          if (done) {
            done.hidden = false;
            // 봇 덫에 걸린 요청도 ok 로 답하지만 토큰이 없다 — 그때는 코드 자리를 비운다
            $("#pf-token").textContent = d.token ? (d.id + " / " + d.token) : "(발급되지 않았습니다)";
          }
        };
        if (!file || !d.token) { finish(); return; }
        say(msg, "영상 올리는 중… 0%");
        uploadVideo(file, { id: d.id, token: d.token }, function (pct) {
          say(msg, "영상 올리는 중… " + pct + "%");
        }).then(function (u) {
          // 영상이 실패해도 프로필 등록 자체는 이미 됐다 — 그 사실을 분명히 알린다
          if (!u.ok) {
            say(msg, "프로필은 등록됐지만 영상 올리기에 실패했습니다: " + (u.error || "") +
              " 내 프로필 관리에서 다시 시도할 수 있습니다.", true);
          }
          finish();
        });
      }).catch(function () {
        btn.disabled = false;
        btn.textContent = "등록 신청";
        say(msg, "연결에 실패했습니다. 잠시 후 다시 시도해 주세요.", true);
      });
    });
  }

  // ---- 관리(수정·삭제) ----
  function initManage() {
    var auth = $("#pm-auth");
    if (!auth) return;
    var cred = null;
    var form = $("#pm-form");
    fillRegions(form && form.querySelector('[name="region"]'));

    auth.addEventListener("submit", function (e) {
      e.preventDefault();
      var msg = $("#pm-msg");
      var v = values(auth);
      say(msg, "확인 중…");
      post("/api/profile/view", { id: v.id.trim(), token: v.token.trim() }).then(function (d) {
        if (!d.ok) {
          say(msg, d.error || "불러오지 못했습니다.", true);
          return;
        }
        cred = { id: v.id.trim(), token: v.token.trim() };
        say(msg, "");
        auth.hidden = true;
        $("#pm-edit").hidden = false;
        ["name", "inst", "intro", "career", "available", "contact", "phone", "video"].forEach(function (k) {
          var el = form.querySelector('[name="' + k + '"]');
          if (el) el.value = d.profile[k] || "";
        });
        var rs = form.querySelector('[name="region"]');
        if (rs) rs.value = d.profile.region || "";
        $("#pm-status").textContent = d.status === "published"
          ? "현재 상태: 공개 중"
          : (d.status === "rejected"
            ? "현재 상태: 게시 보류 (문의는 피드백으로)"
            : "현재 상태: 운영자 확인 대기");
      });
    });

    if (form) {
      form.addEventListener("submit", function (e) {
        e.preventDefault();
        if (!cred) return;
        var msg = $("#pm-status");
        var payload = values(form);
        payload.id = cred.id;
        payload.token = cred.token;
        post("/api/profile/update", payload).then(function (d) {
          if (!d.ok) { say(msg, d.error || "저장 실패", true); return; }
          var fe = $("#pm-video-file");
          var file = fe && fe.files && fe.files[0];
          if (!file) { say(msg, "저장했습니다. 운영자 확인 후 다시 공개됩니다."); return; }
          say(msg, "영상 올리는 중… 0%");
          uploadVideo(file, cred, function (pct) { say(msg, "영상 올리는 중… " + pct + "%"); })
            .then(function (u) {
              say(msg, u.ok ? "저장했습니다. 운영자 확인 후 다시 공개됩니다."
                : ("저장은 됐지만 영상 올리기 실패: " + (u.error || "")), !u.ok);
            });
        });
      });
    }

    var del = $("#pm-del");
    if (del) {
      del.addEventListener("click", function () {
        if (!cred) return;
        if (!window.confirm("정말 지울까요? 되돌릴 수 없습니다.")) return;
        post("/api/profile/delete", cred).then(function (d) {
          if (!d.ok) {
            say($("#pm-status"), d.error || "삭제 실패", true);
            return;
          }
          $("#pm-edit").hidden = true;
          auth.hidden = false;
          auth.reset();
          say($("#pm-msg"), "프로필을 지웠습니다.");
          cred = null;
        });
      });
    }
  }

  // ---- 디렉토리 목록 ----

  // 연주 영상 — 유튜브·비메오만 임베드한다(Worker 가 이미 같은 검증을 하지만,
  // 화면에서도 한 번 더 본다. 저장된 값이 어떤 경로로든 바뀌었을 때 iframe 을 아무 데나
  // 열어 주면 안 되기 때문이다).
  function videoHtml(url) {
    if (!url) return "";
    var m = String(url).match(/(?:youtube\.com\/(?:watch\?v=|shorts\/|embed\/)|youtu\.be\/)([A-Za-z0-9_-]{6,})/i);
    var src = m ? "https://www.youtube-nocookie.com/embed/" + m[1] : null;
    if (!src) {
      m = String(url).match(/vimeo\.com\/(?:video\/)?(\d{6,})/i);
      src = m ? "https://player.vimeo.com/video/" + m[1] : null;
    }
    if (!src) return "";
    return '<div style="position:relative;padding-top:56.25%;margin:10px 0;border-radius:8px;overflow:hidden">' +
      '<iframe src="' + esc(src) + '" loading="lazy" allowfullscreen ' +
      'referrerpolicy="strict-origin-when-cross-origin" ' +
      'style="position:absolute;inset:0;width:100%;height:100%;border:0"></iframe></div>';
  }

  // 올린 파일 재생 — 주소는 Worker 가 내준다(공개된 프로필만 열린다)
  function fileVideoHtml(p) {
    if (!p.videoFile) return "";
    return '<video controls preload="metadata" playsinline ' +
      'style="width:100%;margin:10px 0;border-radius:8px;background:#000" ' +
      'src="' + esc(API + "/v/" + p.id) + '"></video>';
  }

  // 연락 요청 — 등록자의 연락처를 몰라도 닿게 하는 경로. 요청은 운영자가 보고 잇는다
  // (자동 매칭이 아니다 — CLAUDE.md 전략 전제 2026-08-20).
  function askForm(p) {
    var box = document.createElement("div");
    box.className = "pd-ask-box";
    box.style.cssText = "margin-top:10px;padding:12px;background:#faf7f1;border:1px solid #e5ded2;border-radius:8px";
    box.innerHTML =
      '<label class="pf-l">회신받을 이메일<input name="from" maxlength="200" required></label>' +
      '<label class="pf-l">기관·단체 (선택)<input name="org" maxlength="80"></label>' +
      '<label class="pf-l">요청 내용<textarea name="message" rows="3" maxlength="1000"></textarea></label>' +
      '<input name="website" tabindex="-1" autocomplete="off" aria-hidden="true" ' +
      'style="position:absolute;left:-9999px;width:1px;height:1px">' +
      '<button type="button" class="btn-primary pd-send">보내기</button>' +
      '<span class="pd-ask-msg" style="margin-left:10px;font-size:0.88rem"></span>';
    box.querySelector(".pd-send").addEventListener("click", function () {
      var v = {};
      Array.prototype.forEach.call(box.querySelectorAll("input,textarea"), function (el) {
        v[el.name] = el.value;
      });
      v.id = p.id;
      var msg = box.querySelector(".pd-ask-msg");
      msg.textContent = "보내는 중…";
      post("/api/profile/contact", v).then(function (d) {
        if (!d.ok) { msg.style.color = "#8c2f2f"; msg.textContent = d.error || "보내지 못했습니다."; return; }
        box.innerHTML = '<p style="margin:0;font-size:0.9rem">요청을 접수했습니다. ' +
          '포디엄이 확인해 전달해 드립니다.</p>';
      });
    });
    return box;
  }

  function initDirectory() {
    var wrap = $("#pd-list");
    // 임시 저장해 두고 돌아왔으면 등록 버튼이 '이어서 쓰기'가 된다
    var reg = $("#pd-register");
    if (reg && loadDraft()) reg.textContent = "✎ 프로필 이어서 쓰기";
    if (!wrap) return;
    var all = [];
    var rowsShown = [];      // 지금 화면에 그려진 것 — 필터가 걸리면 인덱스가 달라진다
    var fInst = "";
    var fRegion = "";

    function render() {
      var rows = all.filter(function (p) {
        return (!fRegion || p.region === fRegion) &&
          (!fInst || (p.inst || "").indexOf(fInst) >= 0);
      });
      rowsShown = rows;
      var n = $("#pd-count");
      if (n) n.textContent = rows.length + "명";
      if (!rows.length) {
        wrap.innerHTML = '<p style="color:#6b6154;font-size:0.9rem">해당하는 프로필이 없습니다.</p>';
        return;
      }
      // 구인구직 카드와 같은 꼴 — 태그 · 이름 · 한 줄 소개 · '눌러서 상세보기'. 나머지는 상세 창에서 (2026-12-15)
      wrap.innerHTML = rows.map(function (p, i) {
        return '<article class="job-card" data-i="' + i + '" tabindex="0" role="button" aria-haspopup="dialog">' +
          '<div class="top-row">' + tagsHtml(p) + "</div>" +
          "<h3>" + esc(p.name) + "</h3>" +
          (p.intro ? '<div class="meta"><span>' + esc(p.intro) + "</span></div>" : "") +
          '<div class="source-line"><span></span><span>눌러서 상세보기</span></div>' +
          "</article>";
      }).join("");
    }

    function tagsHtml(p) {
      return '<span class="tag inst">' + esc(p.inst) + "</span>" +
        (p.region ? '<span class="tag org">' + esc(p.region) + "</span>" : "") +
        (p.video || p.videoFile ? '<span class="tag ok">연주 영상</span>' : "");
    }

    // ---- 상세 창 — 구인구직 공고 상세와 같은 창(.modal-backdrop) ----
    // 개별 프로필에 별도 URL 을 주지 않는다(v0) — 창은 이 페이지 안에서만 열린다
    var modal = $("#pd-modal");
    var cur = null;
    function closeModal() {
      if (modal) modal.classList.remove("open");
      cur = null;
    }
    function openModal(p) {
      if (!modal || !p) return;
      cur = p;
      $("#pd-m-tags").innerHTML = tagsHtml(p);
      $("#pd-m-name").textContent = p.name || "";
      var link = /^https?:/i.test(p.contact)
        ? '<a href="' + esc(p.contact) + '" target="_blank" rel="noopener nofollow">' + esc(p.contact) + "</a>"
        : (p.contact ? '<a href="mailto:' + esc(p.contact) + '">' + esc(p.contact) + "</a>" : "");
      var contact = link + (p.phone ? (link ? " · " : "") + '<a href="tel:' +
        esc(String(p.phone).replace(/-/g, "")) + '">' + esc(p.phone) + "</a>" : "");
      var rows = [["악기·전공", esc(p.inst)], ["지역", esc(p.region)], ["소개", esc(p.intro)],
        ["경력", esc(p.career)], ["가능 분야", esc(p.available)], ["연락", contact]];
      $("#pd-m-meta").innerHTML = rows.filter(function (r) { return r[1]; }).map(function (r) {
        return "<dt>" + r[0] + "</dt><dd>" + r[1] + "</dd>";
      }).join("");
      $("#pd-m-video").innerHTML = videoHtml(p.video) || fileVideoHtml(p);
      $("#pd-m-ask").innerHTML = "";
      var ab = $("#pd-m-askbtn");
      if (ab) ab.hidden = false;
      modal.classList.add("open");
      var x = modal.querySelector(".modal-close");
      if (x) x.focus();
    }

    function cardOf(e) {
      if (e.target.closest("a")) return null;
      var card = e.target.closest(".job-card");
      return card ? rowsShown[+card.getAttribute("data-i")] : null;
    }
    wrap.addEventListener("click", function (e) { openModal(cardOf(e)); });
    wrap.addEventListener("keydown", function (e) {
      if (e.key !== "Enter" && e.key !== " ") return;
      var p = cardOf(e);
      if (p) { e.preventDefault(); openModal(p); }
    });
    if (modal) {
      modal.addEventListener("click", function (e) { if (e.target === modal) closeModal(); });
      modal.querySelector(".modal-close").addEventListener("click", closeModal);
      $("#pd-m-close").addEventListener("click", closeModal);
      document.addEventListener("keydown", function (e) {
        if (e.key === "Escape" && modal.classList.contains("open")) closeModal();
      });
      // 연락 요청 — 양식을 창 안에 펼친다(등록자 연락처를 몰라도 닿는 경로, 운영자가 확인해 전달)
      $("#pd-m-askbtn").addEventListener("click", function () {
        if (!cur) return;
        var host = $("#pd-m-ask");
        if (!host.querySelector(".pd-ask-box")) host.appendChild(askForm(cur));
        this.hidden = true;
        var first = host.querySelector("input");
        if (first) first.focus();
      });
    }

    var ri = $("#pd-region");
    fillRegions(ri);
    if (ri) {
      ri.addEventListener("change", function () {
        fRegion = ri.value;
        render();
      });
    }
    var ii = $("#pd-inst");
    if (ii) {
      ii.addEventListener("input", function () {
        fInst = ii.value.trim();
        render();
      });
    }

    fetch(API + "/api/profiles").then(function (r) {
      return r.json();
    }).then(function (d) {
      all = (d && d.items) || [];
      render();
    }).catch(function () {
      wrap.innerHTML = '<p style="color:#8c2f2f;font-size:0.9rem">목록을 불러오지 못했습니다.</p>';
    });
  }

  document.addEventListener("DOMContentLoaded", function () {
    initSubmit();
    initManage();
    initDirectory();
  });
})();
