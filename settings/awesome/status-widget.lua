local beautiful = require("beautiful")
local wibox = require("wibox")
local xml_escape = require("gears.string").xml_escape
local dpi = require("beautiful.xresources").apply_dpi

local status_widget = {}

function status_widget.new(glyph)
    local text = wibox.widget.textbox()
    text:set_font(beautiful.status_font)
    text:set_text(glyph)

    local underline = beautiful.status_underline or dpi(3)
    local widget = wibox.container.margin(text, 0, 0, 0, underline, beautiful.border_focus)

    function widget:set_reading(value, icon)
        local reading = xml_escape((icon or glyph) .. " " .. value)
        local markup = reading:gsub("(%d+)%%", function(percent)
            if tonumber(percent) >= beautiful.status_threshold then
                return string.format('<span foreground="%s">%s%%</span>', beautiful.status_high, percent)
            end
        end)
        text:set_markup(markup)
    end

    return widget
end

return status_widget
