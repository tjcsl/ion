function zero(v) {
    return v < 10 ? "0" + v : v;
}

function dateFormat(date) {
    return (date.getFullYear() + "-" +
        zero(date.getMonth() + 1) + "-" +
        zero(date.getDate()) + " 23:59:59");
}

function dateReset(exp) {
    var date = new Date();
    date.setDate(date.getDate() + 14);
    exp.val(dateFormat(date));
}

function date3000(exp) {
    var date = new Date("3000-01-01 00:00:00");
    exp.val(dateFormat(date));
}

/* global $ */
$(function() {
    $("select#id_groups").selectize({
        plugins: ["remove_button"],
        placeholder: "Everyone"
    });

    $("#id_expiration_date").datetimepicker({
        lazyInit: true,
        format: "Y-m-d H:i:s"
    });

    $("select#id_activity").selectize();

    // for approval page
    $("select#id_teachers_requested").selectize({
        plugins: ["remove_button"],
        maxItems: 2
    });

    $("form#announcement_form").on("submit", function (e) {
        if($("#id_notify_email_all").prop("checked")) {
            if(!confirm("This will send an email to ALL users who can see this post. If you have not selected a group, this will email the entire school. Are you sure you want to do this?")) {
                e.preventDefault();
            }
        }

        if($("#id_title").val().match(/\bION\b/) || editor.getData().match(/\bION\b/)) {
            // People frequently write "ION" instead of the correct spelling, "Ion." See https://github.com/tjcsl/ion/issues/805
            Messenger().error('We have detected the use of "ION" in all caps in your announcement. Please correct it to use "Ion", <a href="/docs/terminology" target="_blank" style="color:#7F7FFF">the official name</a>.');
            e.preventDefault();
            return;
        }

        var button = $("button#submit_announcement");
        button.on("click", function(ev) { ev.preventDefault(); })
        button.append(" <i class=\"fas fa-spinner fa-spin\" aria-hidden=\"true\"></i>");

        if ($("input#id_title").val() === "") {
            button.prop("disabled", false);
        }
    });

    // name of <textarea> is content
    var editor = CKEDITOR.replace("content", {
        width: "600px"
    });

    function updateExpirationSuggestions() {
        // Parse the editor's text, not URLs or embedded image data.
        var template = document.createElement("template");
        template.innerHTML = editor.getData();
        template.content.querySelectorAll("script, style").forEach(function (node) {
            node.remove();
        });
        template.content.querySelectorAll("br, img").forEach(function (node) {
            node.replaceWith(" ");
        });
        template.content.querySelectorAll("p, div, li, blockquote, h1, h2, h3, h4, h5, h6, td, th").forEach(function (node) {
            node.before(" ");
            node.after(" ");
        });

        var dates = chrono.parse(template.content.textContent)
            .sort(function (a, b) {
                var aDate = a.end ? a.end.date() : a.start.date();
                var bDate = b.end ? b.end.date() : b.start.date();
                return bDate.getTime() - aDate.getTime();
            })
            .filter(function (val, ind, ary) {
                if (ind) {
                    var aDate = val.end ? val.end.date() : val.start.date();
                    var bDate = ary[ind - 1].end ? ary[ind - 1].end.date() : ary[ind - 1].start.date();
                    return aDate.getTime() !== bDate.getTime();
                }
                return true;
            });
        var list = $(".exp-list").empty();
        $(".exp-header").toggle(dates.length > 0);
        for (var i = 0; i < dates.length; i++) {
            var useDate = dates[i].end ? dates[i].end.date() : dates[i].start.date();
            var suggestion = $("<a>").addClass("exp-suggest-item")
                .attr("data-date", useDate.toISOString())
                .text('"' + dates[i].text + '" - ' + useDate.toDateString());
            list.append($("<li>").append(suggestion));
        }
    }

    editor.on("instanceReady", updateExpirationSuggestions);
    editor.on("change", updateExpirationSuggestions);

    var exp = $("#id_expiration_date");

    if (exp.val() === "" || exp.val() === "3000-01-01 00:00:00") {
        dateReset(exp);
    }

    $(".helptext", exp.parent()).before("<h5 style='display: none' class='exp-header'><b>Suggested Expiration Dates</b></h4><ul class='exp-list'></ul>");
    $(".helptext", exp.parent()).before("<span class='exp-buttons'>" +
        "<a id='date-reset-btn' class='button small-button'>Reset to Default</a>" +
        "<a id='no-expire-btn' class='button small-button'>Don't Expire</a>" +
        "</span>");

    $(".exp-list").on("click", "a", function () {
        exp.val(dateFormat(new Date($(this).data("date"))));
    });

    $("#date-reset-btn").on("click", function () {
        dateReset(exp);
    });

    $("#no-expire-btn").on("click", function () {
        date3000(exp);
    });
});
