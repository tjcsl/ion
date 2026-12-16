/* global $ */
$(function() {
    //$("select").selectize({});
    $("input.datepicker, input[name=date]").datepicker();

    // Set up checkboxes on attendance pages
    var $selectAllMembersCheckbox = $(".take-attendance-roster thead input[type='checkbox']")
    var $membersCheckboxes = $(".take-attendance-roster tbody input[type='checkbox']");

    var updateSelectAllCheckbox = function() {
        var numChecked = $membersCheckboxes.filter(":checked").length;
        if (numChecked === $membersCheckboxes.length) {
            $selectAllMembersCheckbox.prop("checked", true);
            $selectAllMembersCheckbox.prop("indeterminate", false);
        } else if (numChecked === 0) {
            $selectAllMembersCheckbox.prop("checked", false);
            $selectAllMembersCheckbox.prop("indeterminate", false);
        } else {
            $selectAllMembersCheckbox.prop("checked", false);
            $selectAllMembersCheckbox.prop("indeterminate", true);
        }
    }

    var updateBlockCheckboxes = function() {
        $membersCheckboxes.prop("checked", $(this).prop("checked"));
    }

    $selectAllMembersCheckbox.on("click", updateBlockCheckboxes);
    $membersCheckboxes.on("click", updateSelectAllCheckbox);
    updateSelectAllCheckbox();

    $("#attendance-file").on("change", async function() {
        const file = this.files[0];
        if (!file) return;

        const text = await file.text();

        const ids = text.split(/[\r\n]+/)
            .map(row => row.trim())
            .filter(row => row !== "")
            .map(row => row.replace(/^"(\d+)"$/, "$1"));

        const rosterIds = $membersCheckboxes.get().map(checkbox => checkbox.name);
        if (!ids.length || ids.some(id => !rosterIds.includes(id))) {
            window.alert("Use one Ion ID from this roster per row, with no header.");
            return;
        }

        $membersCheckboxes.prop("checked", function() {
            return ids.includes(this.name);
        });
        updateSelectAllCheckbox();
    });

    // Set up accept pass links
    $(".pass-form-submit-link").on("click", function() {
        var form = document.forms[$(this).data("form")];
        form.status.value = $(this).data("status");

        form.submit();
    })
});