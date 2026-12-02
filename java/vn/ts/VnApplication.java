package vn.ts;

import android.util.Log;
import tw.com.mycard.sdk.libs.PSDKApplication;

public class VnApplication extends PSDKApplication {
    @Override
    public void onCreate() {
        super.onCreate();
        try {
            VnCdnProxy.start(this);
        } catch (Throwable t) {
            Log.e("VnCdnProxy", "start failed", t);
        }
    }
}
