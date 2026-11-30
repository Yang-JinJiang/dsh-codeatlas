package com.acme.order.service;

import com.acme.order.mapper.StockMapper;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.stereotype.Service;

@Service
public class StockService {

    @Autowired
    private StockMapper stockMapper;

    public void release(Long orderId) {
        stockMapper.releaseByOrder(orderId);
    }
}
