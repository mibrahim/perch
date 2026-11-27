#ifndef LVGL_H
#define LVGL_H

#include "lv_version.h"
#include "3d/lv_3dmath.h"
#include "3d/lv_gltf_environment.h"
#include "3d/lv_gltf_model.h"
#include "3d/lv_gltf_model_loader.h"
#include "3d/lv_gltf_model_node.h"

#include "config/lv_conf_internal.h"
#include "config/lv_conf_kconfig.h"
#include "core/lv_anim.h"
#include "core/lv_anim_timeline.h"
#include "core/lv_area.h"
#include "core/lv_event.h"
#include "core/lv_ext_data.h"
#include "core/lv_group.h"
#include "core/lv_init.h"
#include "core/lv_matrix.h"
#include "core/lv_obj.h"
#include "core/lv_obj_class.h"
#include "core/lv_obj_draw.h"
#include "core/lv_obj_event.h"
#include "core/lv_obj_pos.h"
#include "core/lv_obj_property.h"
#include "core/lv_obj_property_names.h"
#include "core/lv_obj_scroll.h"
#include "core/lv_obj_style.h"
#include "core/lv_obj_style_gen.h"
#include "core/lv_obj_tree.h"
#include "core/lv_observer.h"
#include "core/lv_refr.h"
#include "core/lv_style.h"
#include "core/lv_style_gen.h"
#include "core/lv_style_properties.h"
#include "core/lv_timer.h"
#include "core/lv_translation.h"
#include "debugging/lv_assert.h"
#include "debugging/lv_check_arg.h"
#include "debugging/lv_check_obj.h"
#include "debugging/lv_monkey.h"
#include "debugging/lv_sysmon.h"
#include "debugging/profiler/lv_profiler.h"
#include "debugging/profiler/lv_profiler_builtin.h"
#include "debugging/test/lv_test.h"
#include "debugging/test/lv_test_display.h"
#include "debugging/test/lv_test_fs.h"
#include "debugging/test/lv_test_helpers.h"
#include "debugging/test/lv_test_indev.h"
#include "debugging/test/lv_test_indev_gesture.h"
#include "debugging/test/lv_test_screenshot_compare.h"
#include "display/lv_display.h"
#include "draw/lv_color.h"
#include "draw/lv_color_op.h"
#include "draw/lv_draw.h"
#include "draw/lv_draw_3d.h"
#include "draw/lv_draw_arc.h"
#include "draw/lv_draw_blur.h"
#include "draw/lv_draw_buf.h"
#include "draw/lv_draw_image.h"
#include "draw/lv_draw_label.h"
#include "draw/lv_draw_line.h"
#include "draw/lv_draw_mask.h"
#include "draw/lv_draw_rect.h"
#include "draw/lv_draw_triangle.h"
#include "draw/lv_draw_vector.h"
#include "draw/lv_grad.h"
#include "draw/lv_image_dsc.h"
#include "draw/lv_palette.h"
#include "draw/lv_snapshot.h"
#include "draw/lv_draw_utils.h"
#include "font/lv_bidi.h"
#include "font/lv_binfont_loader.h"
#include "font/lv_font.h"
#include "font/lv_font_fmt_txt.h"
#include "font/lv_font_manager.h"
#include "font/lv_freetype.h"
#include "font/lv_imgfont.h"
#include "font/lv_symbol_def.h"
#include "font/lv_text.h"
#include "font/lv_tiny_ttf.h"
#include "fs/lv_fs.h"
#include "fs/lv_fsdrv.h"
#include "image/lv_bin_decoder.h"
#include "image/lv_bmp.h"
#include "image/lv_libjpeg_turbo.h"
#include "image/lv_libpng.h"
#include "image/lv_libwebp.h"
#include "image/lv_lodepng.h"
#include "image/lv_image_decoder.h"
#include "image/lv_svg.h"
#include "image/lv_tjpgd.h"
#include "indev/lv_gridnav.h"
#include "indev/lv_indev.h"
#include "indev/lv_indev_gesture.h"
#include "layouts/lv_flex.h"
#include "layouts/lv_grid.h"
#include "layouts/lv_layout.h"
#include "logging/lv_log.h"
#include "lv_types.h"
#include "misc/lv_async.h"
#include "misc/lv_math.h"
#include "misc/lv_ll.h"
#include "osal/lv_os.h"
#include "others/file_explorer/lv_file_explorer.h"
#include "others/fragment/lv_fragment.h"
#include "stdlib/lv_mem.h"
#include "stdlib/lv_sprintf.h"
#include "stdlib/lv_string.h"
#include "themes/lv_theme.h"
#include "themes/lv_theme_default.h"
#include "themes/lv_theme_mono.h"
#include "themes/lv_theme_simple.h"
#include "tick/lv_tick.h"
#include "widgets/lv_3dtexture.h"
#include "widgets/lv_animimage.h"
#include "widgets/lv_arc.h"
#include "widgets/lv_arclabel.h"
#include "widgets/lv_bar.h"
#include "widgets/lv_barcode.h"
#include "widgets/lv_button.h"
#include "widgets/lv_buttonmatrix.h"
#include "widgets/lv_calendar.h"
#include "widgets/lv_calendar_chinese.h"
#include "widgets/lv_calendar_header_arrow.h"
#include "widgets/lv_calendar_header_dropdown.h"
#include "widgets/lv_canvas.h"
#include "widgets/lv_chart.h"
#include "widgets/lv_checkbox.h"
#include "widgets/lv_dropdown.h"
#include "widgets/lv_ffmpeg.h"
#include "widgets/lv_gif.h"
#include "widgets/lv_gltf.h"
#include "widgets/lv_gstreamer.h"
#include "widgets/lv_image.h"
#include "widgets/lv_imagebutton.h"
#include "widgets/lv_ime_pinyin.h"
#include "widgets/lv_keyboard.h"
#include "widgets/lv_label.h"
#include "widgets/lv_led.h"
#include "widgets/lv_line.h"
#include "widgets/lv_list.h"
#include "widgets/lv_lottie.h"
#include "widgets/lv_menu.h"
#include "widgets/lv_msgbox.h"
#include "widgets/lv_qrcode.h"
#include "widgets/lv_rlottie.h"
#include "widgets/lv_roller.h"
#include "widgets/lv_scale.h"
#include "widgets/lv_slider.h"
#include "widgets/lv_span.h"
#include "widgets/lv_spinbox.h"
#include "widgets/lv_spinner.h"
#include "widgets/lv_switch.h"
#include "widgets/lv_table.h"
#include "widgets/lv_tabview.h"
#include "widgets/lv_textarea.h"
#include "widgets/lv_tileview.h"
#include "widgets/lv_win.h"

/* Define LV_DISABLE_API_MAPPING using a compiler option
 * to make sure your application is not using deprecated names */
#ifndef LV_DISABLE_API_MAPPING
    #include "api_map/lv_api_map_v8.h"
    #include "api_map/lv_api_map_v9_0.h"
    #include "api_map/lv_api_map_v9_1.h"
    #include "api_map/lv_api_map_v9_2.h"
    #include "api_map/lv_api_map_v9_3.h"
    #include "api_map/lv_api_map_v9_4.h"
    #include "api_map/lv_api_map_v9_5.h"
#endif /*LV_DISABLE_API_MAPPING*/

/**
 * Gives 1 if the x.y.z version is supported in the current version
 *
 * Usage:
 *
 * Require v6:
 * @code{.c}
 * #if LV_VERSION_CHECK(6, 0, 0)
 *     new_func_in_v6();
 * #endif
 * @endcode
 *
 * Require at least v5.3:
 * @code{.c}
 * #if LV_VERSION_CHECK(5, 3, 0)
 *     new_feature_from_v5_3();
 * #endif
 * @endcode
 *
 * Require v5.3.2 bugfixes:
 * @code{.c}
 * #if LV_VERSION_CHECK(5, 3, 2)
 *     bugfix_in_v5_3_2();
 * #endif
 * @endcode
 *
 * @param x  major version to check against
 * @param y  minor version to check against
 * @param z  patch version to check against
 */
#define LV_VERSION_CHECK(x, y, z) (x == LVGL_VERSION_MAJOR && (y < LVGL_VERSION_MINOR || (y == LVGL_VERSION_MINOR && z <= LVGL_VERSION_PATCH)))

/**
 * Wrapper functions for VERSION macros
 */

static inline int lv_version_major(void)
{
    return LVGL_VERSION_MAJOR;
}

static inline int lv_version_minor(void)
{
    return LVGL_VERSION_MINOR;
}

static inline int lv_version_patch(void)
{
    return LVGL_VERSION_PATCH;
}

static inline const char * lv_version_info(void)
{
    return LVGL_VERSION_INFO;
}
#endif /*LVGL_H*/
