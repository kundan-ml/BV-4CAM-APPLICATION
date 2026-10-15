//! Native webview fitting, not CSS transforms: pointer and image coordinates stay coherent.
pub const REFERENCE_WIDTH: f64 = 1536.0;
pub const REFERENCE_HEIGHT: f64 = 864.0;

pub fn fit_zoom(physical_width: u32, physical_height: u32, dpi_scale: f64) -> Option<f64> {
    if physical_width == 0 || physical_height == 0 || !dpi_scale.is_finite() || dpi_scale <= 0.0 {
        return None;
    }
    let logical_width = f64::from(physical_width) / dpi_scale;
    let logical_height = f64::from(physical_height) / dpi_scale;
    Some(
        (logical_width / REFERENCE_WIDTH)
            .min(logical_height / REFERENCE_HEIGHT)
            .clamp(0.25, 4.0),
    )
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn all_nine_requested_display_profiles_keep_the_same_css_composition() {
        for (width, height) in [(1280, 720), (1920, 1080), (2560, 1440)] {
            for dpi in [1.0, 1.25, 1.5] {
                let zoom = fit_zoom(width, height, dpi).unwrap();
                assert!((f64::from(width) / dpi / zoom - REFERENCE_WIDTH).abs() < 0.01);
                assert!((f64::from(height) / dpi / zoom - REFERENCE_HEIGHT).abs() < 0.01);
            }
        }
    }
    #[test]
    fn resizing_and_invalid_monitor_states_are_safe() {
        assert_eq!(fit_zoom(0, 0, 1.0), None);
        assert_eq!(fit_zoom(1280, 720, 0.0), None);
        assert_eq!(fit_zoom(1280, 720, f64::NAN), None);
        assert!(fit_zoom(1280, 660, 1.5).unwrap() < fit_zoom(1280, 720, 1.5).unwrap());
    }
}
